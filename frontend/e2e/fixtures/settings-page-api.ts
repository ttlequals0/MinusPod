import type { Page, Route } from '@playwright/test';
import { apiPath, fulfillJson, notMocked } from './api-mock';
import { settingsFixture } from './settings-page';
import { processingTimeouts, sharedStub } from './stubs';

export const PROFILES = [
  { id: 1, username: 'owner', displayName: 'Owner', createdAt: 1_700_000_000_000, deviceCount: 0, requestsToday: 0 },
  { id: 2, username: 'alex-k', displayName: 'Alex', createdAt: 1_700_000_000_000, deviceCount: 2, requestsToday: 12 },
];

export interface Stub { body: unknown; status?: number }

// Answers every call the Settings page makes; `extra` supplies or overrides a route by path.
export async function settingsPageApi(page: Page, extra: (path: string) => Stub | undefined = () => undefined, profiles = PROFILES) {
  await page.route('**/api/v1/**', async (route: Route) => {
    const p = apiPath(route);
    const stub = extra(p);
    if (stub) return fulfillJson(route, stub.status ?? 200, stub.body);
    let body: unknown;
    if (p === '/settings') body = settingsFixture();
    else if (p === '/profiles') body = { profiles };
    else if (p === '/settings/whisper-models') body = { models: [] };
    else if (p === '/settings/processing-timeouts') body = processingTimeouts;
    else if (p === '/settings/webhooks') body = { webhooks: [] };
    else if (p === '/auth/tokens') body = { tokens: [] };
    else if (p === '/feeds') body = { feeds: [{ slug: 'example-podcast', title: 'Example Podcast' }], lastRefreshCompletedAt: null };
    else if (p.endsWith('/problems')) body = { count: 0, threshold: 3, problems: [] };
    body ??= sharedStub(p);
    if (body === undefined) return notMocked(route);
    return fulfillJson(route, 200, body);
  });
}
