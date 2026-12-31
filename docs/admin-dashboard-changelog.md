# Admin dashboard changelog

This file tracks the admin dashboard, which is a separate image from the self-hosted app. Its version is set in `admin-dashboard/VERSION`.

## [0.1.4] - 2026-12-29

### Added

- The admin dashboard has a **Cloudflare usage** tab on the Culvert page. It shows the Cloudflare account's usage for the last 7 days against the Workers Free plan daily limits: Worker requests, Durable Object requests and duration, and D1 rows read and written, with errors and peak memory for each day. It requires a Cloudflare API token with the Account Analytics: Read permission, set on the **Settings** page or with `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`.
