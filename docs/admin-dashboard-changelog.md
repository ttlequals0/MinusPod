# Admin dashboard changelog

This file tracks the admin dashboard, which is a separate image from the self-hosted app. Its version is set in `admin-dashboard/VERSION`.

## [0.1.4] - 2026-12-29

### Added

- The admin dashboard has a **Cloudflare usage** tab on the Culvert page. It shows the Cloudflare account's usage for the last 7 days against the Workers Free plan daily limits: Worker requests, Durable Object requests and duration, and D1 rows read and written, with errors and peak memory for each day. It requires a Cloudflare API token with the Account Analytics: Read permission, set on the **Settings** page or with `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`.

## [0.1.3] - 2026-12-25

### Added

- The admin dashboard shows how many AdSieve users and contributors there are, on the Overview and above the tabs on the AdSieve page. It also shows how many instances are registered with Culvert, on the Overview and on the Culvert **Usage** and **Health** tabs, once the relay reports that number.
- The admin dashboard's **Settings** page ends with the dashboard version, which links to its source on GitHub, and a **Documentation** link.

### Changed

- The admin dashboard shows plain connection-test errors, warns on unsaved Settings edits, raises modal toasts above backdrops, and fixes narrow-screen layouts and keyboard navigation.
