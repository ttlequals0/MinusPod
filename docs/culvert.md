# Culvert (feed relay)

[< Docs index](README.md) | [Project README](../README.md)

---

Culvert is in Beta.

## Contents

- [What it is](#what-it-is)
- [What it does not do](#what-it-does-not-do)
- [What using Culvert exposes](#what-using-culvert-exposes)
- [Requirements](#requirements)
- [Turn it on](#turn-it-on)
- [The remote address](#the-remote-address)
- [Connection states](#connection-states)
- [Turn it off](#turn-it-off)
- [Reset address and Rotate secret](#reset-address-and-rotate-secret)
- [Change the relay server](#change-the-relay-server)
- [Backups and restores](#backups-and-restores)
- [gPodder and Audiobookshelf sync](#gpodder-and-audiobookshelf-sync)
- [Run your own relay](#run-your-own-relay)
- [The Mac app](#the-mac-app)
- [Known limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)
  - [Remote feeds are slow after moving the server](#remote-feeds-are-slow-after-moving-the-server)

## What it is

Some podcast apps, such as Pocket Casts, Overcast, and Castro, fetch feeds from their vendors' servers, so they need a public feed address. [Local access](security-and-storage.md#local-access) lists which apps need one. Without Culvert, a public address requires a tunnel, a reverse proxy, or a port forward.

Culvert gives a MinusPod server with no inbound access a public feed address with a single setting. MinusPod opens a connection to a relay server and keeps it open. A podcast app requests a feed from the relay's address; the relay forwards the request over that connection, MinusPod answers it, and the relay returns the response. No port needs to be opened on your network.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/culvert-flow-dark.svg">
  <img alt="A podcast app asks the Culvert relay for a feed. The relay checks the address and passes the request down a connection your MinusPod opened, then returns the answer. Feeds and episodes are reachable; the web interface and API are not" src="images/culvert-flow-light.svg">
</picture>

The official relay is `culvert.minuspod.app`. The relay is a separate open-source project, [Culvert](https://github.com/ttlequals0/Culvert).

Culvert adds a second address alongside the one MinusPod already has, so existing subscriptions retain their address unless enabling Culvert also turns on Authenticated feeds.

## What it does not do

- It provides no access to the web interface or the REST API. A relayed request can reach only what the [feed-only port](security-and-storage.md#feed-only-port) serves: the feed, episode audio, transcripts, chapters, and artwork, and only via GET and HEAD.
- It serves nothing while your server is off. The relay retains no copy of a feed or an episode.
- It has no accounts and no sign-up.
- It does not hide traffic from the relay operator (see below).
- It is not available in the hosted demo.

## What using Culvert exposes

### Short version

A relay operator could learn what you listen to. They cannot get into your MinusPod, your accounts, or your network. For public podcasts, that is a small exposure.

### What a relay can never reach

- The MinusPod web interface, the API, and your password. Culvert relays only what a podcast app fetches: feeds, audio, artwork, transcripts, and chapters.
- Your LLM and transcription API keys. They never pass through the relay.
- Anything else on your network.

### What leaves your computer

Culvert is a reverse proxy run by someone else. Your traffic is encrypted between the podcast app and the relay, and again between the relay and MinusPod. In between, the relay's code processes it unencrypted.

| What | Who can see it | Kept by the relay | Kept in Cloudflare analytics |
|---|---|---|---|
| Feeds, audio, artwork, transcripts, chapters | Relay operator and Cloudflare, in transit | No | No |
| Your feed key | Relay operator and Cloudflare, in transit | No | Not confirmed, so treat it as kept |
| The listening device's IP address and app name | Relay operator and Cloudflare, in transit | No | A sample, up to 31 days |
| The request path (your address token and a scrambled show ID) | Relay operator and Cloudflare, in transit | No | A sample, up to 31 days |
| Request, byte, and connected-time totals for your server | Relay operator | 30 days | No |
| A scrambled form of your server's IP address | Relay operator | Until your server has been away 90 days | No |

The path shows which episodes are fetched and when, recording listening habits. Whoever holds the feed key can fetch your feeds until you regenerate it. The relay operator can view Cloudflare's sample.

Show names are removed from remote addresses. Each is replaced with a hash generated with a key that never leaves your server. The feed itself still passes through, so the names remain visible in the traffic.

With review links in episode notes enabled, relayed feeds include those links, which show your local address and the real feed names. Disabling the setting removes them.

### What your own server receives

Your server receives the listener's address and app name, and uses them for rate limits, [Download History](download-history.md), and the blocked user agent list.

### Other users

Access to your feeds requires the feed address and a valid feed key.

- Your address contains a random 64-character token.
- Each show's address is encrypted with a key that never leaves your MinusPod.
- The feed key is required on every request.
- The relay has no public server list or search.

### Where a feed address is more likely to leak

Your podcast app is the most likely place. This applies to any public address, including those behind a tunnel or reverse proxy.

- Some podcast apps send your feed address to their servers, which fetch the feed for you. That company then holds the full address, key included.
- Some services list feeds that users add. MinusPod marks its feeds as not for listing by default. A service can ignore that.
- Sharing an episode from a podcast app can expose the audio address, key included.

If a feed address is compromised, regenerate the feed key under Settings > Data and security > Authenticated feeds. Give each person their own subscriber feed URL there, so a single leaked address can be cut off without affecting the others.

### When to choose something else

Run your own relay, or use a tunnel or VPN that you control to reach the feed port, in these cases:

- You relay paid or private podcasts.
- You use local feeds made from your own audio files.
- You do not want anyone outside your home to have a record of what you listen to.

A relay that you run yourself removes the operator from the list above. Cloudflare still handles the traffic.

### Rules for the official relay

Do not share a remote address publicly. It is for your own listening and for people you have deliberately given a feed key to.

The relay's own pages are the authority on these points: [privacy and retention](https://github.com/ttlequals0/Culvert/blob/main/docs/privacy.md) and [acceptable use](https://github.com/ttlequals0/Culvert/blob/main/docs/acceptable-use.md). Read both before turning Culvert on.

## Requirements

- **Secret encryption.** Culvert stores its address values in the database using the same encrypted path as provider keys. Secret encryption is enabled when `MINUSPOD_MASTER_PASSPHRASE` is set, or on a fresh install that generated an encryption key. An install that has run without either requires `MINUSPOD_MASTER_PASSPHRASE` set in the container environment and a restart before Culvert can be turned on. See [Provider key encryption](security-and-storage.md#provider-key-encryption). Without it, the Culvert switch is off, and Settings explains how to fix it.
- **Authenticated feeds.** Every request through Culvert requires a feed key, so [Authenticated feeds](security-and-storage.md#authenticated-feeds-optional) are required. New installs start with it on. If it is off when you turn Culvert on, MinusPod turns it on. Local feed URLs then gain a key, which changes them once. Re-add them in your apps, or use an OPML export. Authenticated feeds cannot be turned off while Culvert is on.
- **A server that stays on.** While your server is off, remote feeds do not load.

## Turn it on

In Settings > Data and security, open **Culvert (feed relay)**.

1. Switch **Use Culvert** on.
2. Read the prompt, **Turn on Culvert?** It explains that the feed address becomes public through the relay and that feeds and audio pass through it. The official relay keeps no copy or record of what you listen to, while another relay's operator decides what it keeps. It also indicates that the server must stay on, and when Authenticated feeds is off, it will be turned on and local feed URLs will change once. It links to the acceptable use policy and the privacy statement.
3. Select **Turn on Culvert**. MinusPod creates the address, connects, and shows the connection state. See [Connection states](#connection-states).

The first-run setup includes the same choice in its **Feed access** step. See [Quick Start](installation.md#quick-start).

If Authenticated feeds was turned on for you, export an OPML file from Settings > Data and security > Data management to re-add the local feeds in your apps.

## The remote address

Each feed has a remote feed address alongside its local one. It has this shape:

```
https://culvert.minuspod.app/r/<address token>/<hashed show name>?key=<feed key>
```

The address token is the same for every feed on this server and is created on first use. Treat a remote address like a password: the token and the key are both embedded in it.

- **Copy menu.** While Culvert is on, a feed's copy button opens a menu with **Copy local feed** (for apps on your network) and **Copy remote feed** (works anywhere through Culvert). With Culvert off, the button copies the local address as before.
- **QR code.** A feed with a remote address has a QR button beside the copy button on the feed list, feed cards, and feed page. When the relay has an add page, the dialog shows one code for it. Scan it with the phone's camera, then select your podcast app on that page. The feed address remains after the `#` in the link, so the relay does not receive it in the page request. A subscription button can pass it to the selected app or service. Otherwise, it asks whether the phone is an iPhone or iPad or an Android phone, then shows a code for the subscribe link, with **Copy link** as a fallback. On Android, the link retains the secure `https://` address. Apple Podcasts turns any subscribe link into plain `http://` and would send the feed key in clear text, so on iPhone or iPad, the code contains the `https://` address itself. Scan it, copy the address, then in Apple Podcasts open Library, the menu (three dots), and **Follow a Show by URL**, and paste it. Drawing the code sends no network request.
- **Both addresses work.** A request that arrives directly receives the local address in its links. A request that arrives through Culvert receives the remote address in its links, so the audio and artwork follow the address that the feed was fetched through.
- **Moving a subscription means re-adding it.** A podcast app subscription is one URL. To move a show between local and remote, add it again in the app. The OPML export is the bulk path: in the dashboard's Export OPML dialog and under Settings > Data and security > Data management, choose **Remote addresses (Culvert)**. The file is named `minuspod-feeds-remote.opml`. The choice appears only while Culvert is on and applies to modified feeds. Original feeds always use the upstream source URLs. Use **Download file** and import the file in the app.
- **Recents.** The Recents feed works through Culvert. Its path names no show, so it is not hashed. The episodes inside it use hashed names like any other feed.
- **Feed keys.** Remote requests always require a feed key, global or scoped to a feed. A request without a valid key is rejected before any processing starts.
- **API.** Feed objects include `remoteFeedUrl` alongside `feedUrl`. See [API & Webhooks](api-and-webhooks.md).

## Connection states

The state appears in the Culvert section when Culvert is on, but not when it is off. It also appears under System status in the System health list.

| State | What it means | What to do |
|---|---|---|
| Connected | The relay is serving your feeds. Podcast apps can use the remote addresses. | Nothing. |
| Connecting | MinusPod is establishing a connection to the relay. This takes a few seconds. | Wait. |
| Reconnecting | The connection dropped, and MinusPod is trying again. Remote feeds may fail until it reconnects. | Act only if this persists. |
| Offline | MinusPod cannot reach the relay and continues to retry. | Check this server's internet connection and the relay server. |
| Limited | The relay is limiting this instance for now. MinusPod waits and retries automatically. Remote feeds may be slow or reject requests in the meantime. | Wait. |
| Address lost | The relay no longer has this address, or the stored address cannot be used. MinusPod does not create a new one for you. | Reset the address, then add your feeds again in your podcast apps. |
| Secret rejected | The relay rejected this instance's secret. This usually means a database backup from before a reset or rotation was restored. | Reset the address. Every remote URL changes. |
| In use by another instance | Another MinusPod is connected with this address, for example, a restored copy of this database. | Turn Culvert off on the other one, or reset the address here. |
| Relay version not supported | This MinusPod and the relay no longer speak the same version, so Culvert is paused. MinusPod checks again every hour. | Update MinusPod. |
| No status yet | The background process has not reported recently. | Wait a minute, then reload. If this persists, check the server log. |

While the state is not connected, a **Last error** line shows the short reason from the last attempt, and **Last connected** shows when it last worked.

While connected, MinusPod regularly sends a heartbeat to the relay. Once the relay detects a stale heartbeat, podcast apps receive an immediate "offline" response instead of waiting 30 seconds. MinusPod detects a dead connection after waking and reconnects.

MinusPod never creates a new address automatically. When the stored address is missing, unreadable, or rejected, it shows one of the states above and waits for you.

## Turn it off

Switch **Use Culvert** off. MinusPod closes the connection and retains the address.

- Remote URLs return 503 while Culvert is off. They work again, unchanged, when you turn it back on.
- Local feeds are not affected.
- The relay forgets an address that has not connected for its idle period. The idle period comes from the relay, and the app shows the date it knows it: "The relay keeps your address until ...". After that, the old remote URLs return 410 and cannot be used again. Turn Culvert on before then to keep them. If the date has passed, use [Reset address](#reset-address-and-rotate-secret) and add the feeds again.
- Authenticated feeds stay on.

## Reset address and Rotate secret

Both are under **Address** in the Culvert section, once an address exists.

| Action | What changes | What stays |
|---|---|---|
| **Reset address** | A new address token, secret, and show-name key. Every remote URL changes. Podcast apps that use a remote URL stop updating until you add the feeds again, for example, via a remote OPML export. A confirmation appears first. It works whether Culvert is on or off, and regardless of the stored address's state. | Local feed URLs. |
| **Rotate secret** | The secret that this server uses to prove it owns the address. | The address and every remote URL. |

Rotate secret requires the Connected state. A note under the buttons shows the result. If MinusPod could not complete a rotation, the note explains why, and the next connection resolves it.

## Change the relay server

The **Relay server** field contains the relay's address. The default is the official relay. Changing it to a different server is a reset: the address values are replaced, so nothing registered with one relay is ever presented to another. Every remote URL changes. MinusPod prompts you to confirm first. The old relay forgets the old address automatically. With no address yet, or for the same server, the new value is only saved. **Reset to default** restores the relay server to the default relay, with the same confirmation as any other server change.

The URL must use `https`. Plain `http` is accepted only for a loopback host.

## Backups and restores

The address values (the address token, the secret, and the show-name key) are stored in the database, encrypted with the same key as your provider keys. Every database backup contains them. A restore with the saved passphrase restores the same remote URLs. See [Restore and passphrase rotation](security-and-storage.md#restore-and-passphrase-rotation).

The values are not part of a [configuration export](configuration-import-export.md), so importing one never moves an address to another install.

| What happened | What you see | What to do |
|---|---|---|
| The server is down for a while | Remote feeds fail during the outage, then resume on the same URLs. | Nothing, as long as it returns before the relay's idle period ends. |
| The database is restored from a backup with the saved passphrase | Feeds resume on the same URLs. | Restore the backup with the saved encryption key. |
| The address values are lost: no backup, or the encryption key is lost with the database intact | Address lost. Remote feeds stop refreshing. Old URLs return 503, then 410 once the relay forgets the address. | Reset the address and re-add the feeds, for example, from the remote OPML export. |
| The database is restored from before a reset or a rotation | A rotated secret may be rejected. An old address may reconnect until the relay expires it. | Reset the address and re-add the feeds. |
| The same backup runs on two machines | In use by another instance. Feeds flap because each connection closes the other. | Turn Culvert off on one of them. |
| The relay loses its own records | Nothing requires action. | The relay holds nothing that you need to recover. Your server is the source of truth for the address. |

Old URLs cannot be redirected to new ones. Without the secret, nobody can prove they owned the old address.

## gPodder and Audiobookshelf sync

[gPodder sync](gpodder-sync.md) and [Audiobookshelf sync](audiobookshelf-sync.md) each have a **Feed addresses** choice: **Local addresses** (Default) or **Remote addresses (Culvert)**. The remote choice appears only while Culvert is on.

- Changing the choice updates the pushed feeds on the next sync.
- When Culvert is turned off, a target set to remote retains what it pushed and shows a warning: nothing new is sent, and nothing is removed. It does not fall back to local addresses because that would swap subscriptions on your other devices twice for what may be a short pause. Turn Culvert on, or choose local addresses.
- When the address is reset, a target set to remote pushes the new addresses on its next run.

## Run your own relay

The relay is open source. To use your own, enter its address in the **Relay server** field. Changing the server is a reset, as above. See the [Culvert repository](https://github.com/ttlequals0/Culvert) for instructions on deploying one. Whoever runs a relay sets its own limits, rules, and privacy practices.

## The Mac app

The Mac app's first-run setup shows the **Feed access** step with two choices: **Culvert relay (suggested)** and **Local network only**. Culvert is preselected when secret encryption is enabled. **Local network only** retains the address that the app supplies. See [macOS app](installation.md#macos-app).

The menu bar item provides these controls.

- **Status line.** While Culvert is on, the menu bar status line ends with the connection state, for example, "Culvert connected".
- **Keep Mac Awake for Culvert.** On by default. While Culvert is on, the app prevents the Mac from going to sleep automatically, so remote feeds continue to load. The display can still sleep. Turn it off in the menu to let the Mac sleep. This stops only idle sleep. A closed lid still puts the Mac to sleep unless it is on power with an external display attached, and remote feeds stop until it wakes.
- **Reconnect.** After the Mac wakes or its network changes, the app asks the server to reconnect to the relay immediately. A healthy connection is maintained.
- **Add to My Phone...** While Culvert is on, the page it opens shows remote addresses. When the relay has an add page, each feed has a Subscribe button that opens it on iPhone, iPad, and Android. Otherwise, an iPhone or iPad shows a Copy button for each feed, with the Apple Podcasts steps above the list instead of a Subscribe link. With **Allow Other Devices on My Network** off, the item opens the Feeds page instead, where each feed has a QR code.

## Known limitations

- The relay operator and Cloudflare can see relayed traffic in transit.
- The official relay has daily limits shared by all users, so heavy use by others may slow it or temporarily stop it. Limits are best effort.
- Your server must be online. Nothing is served while it is offline.
- Resetting the address or changing the relay server breaks every remote subscription.
- A subscription moved between local and remote must be re-added in the podcast app.
- The relay remains where it was first placed. See [Remote feeds are slow after moving the server](#remote-feeds-are-slow-after-moving-the-server).
- The [relay status](https://github.com/ttlequals0/Culvert/blob/main/docs/status.md#checked-on-the-deployed-relay) records Apple Podcasts playback and a Pocket Casts feed fetch. [Local access](security-and-storage.md#local-access) describes which apps fetch from their own servers and therefore need a public address.

## Troubleshooting

Check the state in Settings first. See [Connection states](#connection-states).

| Symptom | Cause | Fix |
|---|---|---|
| A remote feed returns 401 | The request lacks a valid feed key. Every request through Culvert requires one. | Copy the feed again with **Copy remote feed**, which includes the key, and re-add it. After regenerating the key, re-add the feed with the new URL. |
| 503 | The server is off, Culvert is off, or MinusPod is not connected. A 503 with a retry delay may also mean an episode is still processing, as it does on the local address. | Check the state. Turn Culvert on or wait for Connected. |
| 410 | The relay expired or tombstoned the address. | Reset the address and add the feeds again. |
| 404 | The relay does not know the address, or the path is not served by any feed route. | Check the URL. If the address was never connected, turn Culvert on and wait for Connected. |
| 429 | The relay is limiting this instance. | Wait. The state shows Limited. |
| 502 or 504 | MinusPod did not respond in time or could not produce a response. | Check the server log and its load. |
| Artwork or audio does not load | The feed was added through the local address, so its links point there. Or the key is missing, or the state is not Connected. | Add the feed with **Copy remote feed**. Check the state. |

### Remote feeds are slow after moving the server

Culvert places your relay near where MinusPod first connected, and it remains there. If the server has since moved far away, or the first connection went through a VPN, traffic takes a detour.

Resetting the Culvert address creates a new relay near the server's current location. A reset changes every remote feed address, so each subscription in your podcast app has to be added again. Reset only if the slowdown is worth that.

More: [Troubleshooting by symptom](troubleshooting.md).

---

[< Docs index](README.md) | [Project README](../README.md)
