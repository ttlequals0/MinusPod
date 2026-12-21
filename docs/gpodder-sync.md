# gPodder sync

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)

Push the feeds MinusPod serves to a gPodder server, so podcast apps that sync with that server pick them up.

---

## Contents

- [What it does](#what-it-does)
- [Set it up](#set-it-up)
- [Which servers](#which-servers)
- [Server URL rules](#server-url-rules)
- [Which feeds are pushed](#which-feeds-are-pushed)
- [Authenticated feeds](#authenticated-feeds)
- [Local or remote addresses](#local-or-remote-addresses)
- [Replacing the original feed](#replacing-the-original-feed)
- [When it runs](#when-it-runs)
- [What it never does](#what-it-never-does)
- [Turning it off or changing the account](#turning-it-off-or-changing-the-account)
- [BASE_URL](#base_url)
- [Troubleshooting](#troubleshooting)
- [Privacy](#privacy)

## What it does

MinusPod adds the URL of each feed it serves to the gPodder server as a subscription, and removes it when you delete the feed. Sync is one way, from MinusPod to the server, and starts disabled (Default: off).

The settings and actions are also in the REST API; see [API & Webhooks](api-and-webhooks.md).

## Set it up

1. Make sure the feed address is set to the public address of this instance, in the setup screen, Settings, or `BASE_URL` (see [BASE_URL](#base_url)).
2. Open Settings, General, Integrations, gPodder sync.
3. Turn on **Enable gPodder sync** (Default: off).
4. Enter **Server URL**, **Username** and **Password**. Example: `https://sync.example.com`, `alice`.
5. Leave **Device name** (Default: `minuspod`) as it is, or change it. This is the device MinusPod pushes to. Use 1 to 64 letters, digits, underscores, dots or hyphens.
6. Select **Save**. The test uses the saved values, so save before you select **Test connection**.
7. Under **Also push to these devices**, tick the devices your apps use, for example `phone`. Select **Refresh list** to reload the list from the server. See [Which servers](#which-servers).
8. Under **Feeds to sync**, choose the feed kinds. See [Which feeds are pushed](#which-feeds-are-pushed).
9. Select **Save**. The first sync runs after the wait set in **Wait after a change (seconds)**. **Sync now** runs it at once.

## Which servers

MinusPod speaks the gPodder API used by gpodder.net, oPodSync and Podfetch. It was tested against oPodSync and Podfetch in local containers. gpodder.net was checked only against its API documentation and server source.

| Server | Subscription list | What to do |
|---|---|---|
| oPodSync | One per account | Nothing. Every app on the account sees the push. |
| gpodder.net | One per device | Tick the devices your apps use under **Also push to these devices**. |
| Podfetch | One per device | Same as gpodder.net. Enable its gPodder integration and use a non-admin user. |

Nextcloud gPodder Sync is a different protocol and is not supported.

How these servers behave:

- Neither oPodSync nor Podfetch reports an unknown device. A ticked device that no longer exists is pushed to without an error. The list marks it "not found".
- A password changed on the server is noticed at the next upload or with **Test connection**.
- On oPodSync the replace switch removes the original for the whole account, because the list is per account.
- Changing the device name or unticking a device leaves what was already pushed there.

gpodder.net's operators say the service may be reduced or stopped, and that inactive accounts are archived after 6 months. A self-hosted server is the safer choice.

## Server URL rules

- HTTPS is required.
- Plain HTTP is accepted only for `localhost` and literal private or loopback IP addresses, such as `http://192.168.1.20:8080`. A LAN hostname such as `nas.lan` needs HTTPS or an IP address. The form warns while the URL starts with `http://`, because the password then travels unencrypted.
- The URL must not contain a username or password, a query string or a fragment.
- Redirects are not followed. A server that redirects, for example from http to https, is reported. Enter the final URL.

## Which feeds are pushed

**Feeds to sync** has a switch for each of four kinds:

| Kind | Default |
|---|---|
| Subscribed | On |
| YouTube | On |
| Local | Off |
| Recents | Off |

The pushed URL is the MinusPod feed URL, the same one the OPML export gives. A feed waiting for deletion is not pushed. Turning a kind off removes its URLs at the next pass.

## Authenticated feeds

With authenticated feeds on, each pushed URL contains the feed key. The sync server and every synced app then hold the key. The section shows a warning while this applies.

Changing the key, or turning authentication on or off, changes every URL. MinusPod removes the old URLs and adds the new ones. Apps subscribe again, and listening state on the old subscriptions is lost. The feed authentication switch and **Regenerate key** warn first while gPodder sync is on.

## Local or remote addresses

Under **Feed addresses**, **Addresses to send to gPodder** is **Local addresses** (Default) or **Remote addresses (Culvert)**. The remote choice appears only while [Culvert](culvert.md) is on. With remote addresses, the pushed URLs are the Culvert ones, so the apps can fetch from anywhere, and sync does not need a feed address to be set.

- Changing the choice updates the pushed feeds on the next sync.
- When Culvert is off or has no usable address, a target set to remote keeps what it pushed and shows a warning. Nothing new is sent and nothing is removed. It does not fall back to local addresses. Turn Culvert on, or choose local addresses.
- When the Culvert address is reset, the next run pushes the new addresses and removes the old ones.

## Replacing the original feed

**Remove the original feed when adding the MinusPod one** (Default: off). When on, MinusPod also removes the original podcast URL of a subscribed feed from the server as it adds the MinusPod URL. That way the app does not list the show twice.

- Subscribed feeds only. Local, YouTube and Recents feeds have no original URL.
- Best effort. The original is removed only when the server holds exactly the same URL. An app that stored a different spelling keeps its subscription.
- Done once per feed and device. If you subscribe to the original again later, MinusPod leaves it alone.
- Deleting the feed in MinusPod removes the MinusPod URL. It does not bring the original back.

## When it runs

An idle instance makes no requests. A pass runs when something changed:

- a feed is added or removed (by any route, including OPML import and configuration import)
- the feed key changes, or feed authentication is switched
- the gPodder settings are saved
- MinusPod starts (this also covers a database restore and a `BASE_URL` change)

A pass starts after the wait time with no further change, so importing 50 feeds is one upload. Changes are checked once a minute, so allow up to a minute more. A scheduled **full check** compares everything to catch drift. **Sync now** runs a pass at once and ignores both timings.

| Setting | Default | Range | Meaning |
|---|---|---|---|
| Wait after a change (seconds) | 30 | 0 to 600 | Quiet time after a change before the upload |
| Full check every (hours) | 24 | 0 to 168 | 0 turns the full check off, so sync runs only on a change |

- After a network error or a server error, MinusPod retries with a growing delay, up to 6 hours between tries, whether or not anything else changed.
- After a refused login, a redirect or an unreadable saved password it stops until the next change, a save or **Sync now**.
- A rejected request or a missing device for one target does not stop the others. The full check tries that device again.

## What it never does

- Remove a subscription it did not add. The one exception is the original feed, when the replace switch is on.
- Follow a redirect.
- Send the password anywhere but the configured server.
- Import subscriptions from the server.
- Sync episode actions such as play position.

## Turning it off or changing the account

Turning sync off stops it. What was already pushed stays on the server.

Changing the server URL or the username starts fresh on the new account: MinusPod treats it as empty and pushes everything. The old account is left untouched.

- Enter the password again in the same save, so a saved password cannot be sent to another server by changing the URL alone.
- Clearing the server URL also clears the saved password.
- A different spelling of the same URL (capitals, a trailing slash) is not a change.

A configuration import brings the gPodder settings in turned off. Turn sync on in Settings when the instance should push its feeds. If the imported server or username differs and the file holds no password, the saved password is removed.

## BASE_URL

Pushed URLs are built from the feed address: the `BASE_URL` environment variable, or the address saved in Settings. While neither is set, or the address points at `localhost`, a loopback address or `0.0.0.0`, sync is blocked so that no `http://localhost:8000` URL reaches your apps. Set it to the public address of this instance. A saved address applies without a restart; after changing `BASE_URL` in `.env`, run `docker compose up -d`. See [Environment Variables](environment-variables.md).

## Troubleshooting

The status line under the settings shows the last result.

| Message | Cause | Fix |
|---|---|---|
| Enter the server URL, username and password. | One of the three is not saved. | Fill in and save. |
| The saved password cannot be read. Enter it again. | The stored password cannot be decrypted, for example after the secret key changed. | Enter the password again and save. |
| Set BASE_URL to the public address of this server. Feeds cannot be pushed with a local address. | The feed address is unset or local. | Set it in Settings (or `BASE_URL` in `.env`, then run `docker compose up -d`). |
| The server URL is not valid. | The saved URL breaks the [URL rules](#server-url-rules). | Correct it and save. |
| The server refused the username or password. | Wrong credentials, or a Podfetch admin user. | Check the credentials. Sync resumes after a change, a save or **Sync now**. |
| Could not reach the server. Retrying. | Network error, timeout, or a 429 or 5xx answer. | Check the server and the URL. MinusPod retries. |
| The server redirected the request. Use its final URL. | The server answered with a 3xx redirect. | Save the final URL. Sync resumes after a save or **Sync now**. |
| The server rejected the request. | The server answered 400. | Check that the server supports the gPodder API and that the device name is valid. |
| Device phone was not found on the server. | A ticked device no longer exists, on a server that reports it. | Untick it, or run **Refresh list**. |
| The server does not offer the gPodder device list. Check the server URL. | **Test connection** got a 404. | Use the server's base URL, and enable its gPodder API (Podfetch). |
| The server returned HTTP and a status code. | **Test connection** got a status not listed above. | Read the server's log. |
| Enter the password again to change the server or username. | The server URL or username was changed without the password in the same save. | Type the password and save. |
| A sync is already running. | **Sync now** while another pass holds the lock. | Wait and try again. |

After a database restore, the list MinusPod believes it pushed may not match the server. MinusPod cannot read the server's list. It adds again a subscription the server lost, but does not remove one the server still holds for a feed deleted since the backup. Remove it in your app.

## Privacy

What leaves the instance, and only to the configured server:

- the feed URLs, including the feed key when authenticated feeds are on
- the device name, and the caption `MinusPod` for it
- the username and password, as HTTP Basic credentials on each request

The password is stored encrypted and not written to logs. The only API response that contains it is the configuration backup, which holds every saved credential.
