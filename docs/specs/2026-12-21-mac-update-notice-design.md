# Mac app update notice: design

Status: built, not shipped yet. Builds on the update check in
`src/update_checker.py` and the Mac launcher in `packaging/macos/launcher/`.

## Intent

The Mac app had no updater. The server checks GitHub Releases about every 24
hours and the web UI banner links to the release page, but the user then had
to find the DMG, quit the app and drag the new copy into Applications. With
the window closed nothing announced an update, quitting stopped running jobs
without a warning, and a release could show as available before its DMG was
attached, because the Mac build runs after the release is published.

## Approaches considered

| Approach | Gain | Cost |
|---|---|---|
| Native notice (chosen) | Small change; no new trust surface; the app is replaced by the normal drag install | The user still replaces the app by hand |
| In-app updater (Sparkle or a self-replacing helper) with a signed update feed | One-click update | A signing key and an appcast to publish and protect, a helper that replaces a notarized bundle while it runs, and a new class of failure: a bad feed or key mistake ships code to every install |

The notice was chosen because the fix users need is knowing an update exists
and getting the right file, and it adds no way to push code to an install. The
updater stays possible later; the notice does not block it.

## Built

- The update status carries `macDownloadUrl`, the `MinusPod-<version>-arm64.dmg`
  asset that `macos-app.yml` attaches, taken from the releases response already
  fetched. Only an https URL on `github.com` or `objects.githubusercontent.com`
  for an uploaded asset of that exact name is accepted.
- When the Mac app started the server, a release without its DMG is not
  announced. Other platforms behave as before. The channel, the 6 hour cache
  and the daily check are unchanged.
- Launcher-only routes `GET /app/update` and `GET /app/processing` (loopback
  plus the launcher secret, as for Culvert). The launcher cannot call
  `/episodes/processing` because it has no session.
- The banner shows **Download update** next to the release notes link when the
  status has `macDownloadUrl`.
- The menu bar item **Update available: `<version>`** with **Download update**
  and **Release notes**; one notification per version, remembered in user
  defaults; clicking it opens the download.
- Quit asks first while episodes are processing. Cancel is the default button.
  A server that does not answer within 2 seconds, or a quit from a signal,
  skips the question.
- User docs: [Updating the Mac app](../installation.md#updating-the-mac-app).

## Left for later

- An in-app updater with a signed feed.
- A DMG for Intel Macs, if one is ever built: the asset name carries the
  architecture and the matcher would need a second name.
- Asking before the restart actions (Restart Server, the network toggle),
  which also stop jobs.
- Verifying the downloaded DMG before opening it.
