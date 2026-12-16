import type { Route } from '@playwright/test';

// Path of a request under /api/v1, e.g. '/auth/status'.
export const apiPath = (route: Route) => new URL(route.request().url()).pathname.replace(/^.*\/api\/v1/, '');

export const fulfillJson = (route: Route, status: number, body: unknown) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

// Unmocked routes answer 404: the client retries 5xx GETs with backoff, which stalls the page for seconds.
export const notMocked = (route: Route) => fulfillJson(route, 404, { error: 'not mocked' });

export interface Call { path: string; method: string; body?: unknown }

export function recordCall(route: Route, calls: Call[]) {
  const req = route.request();
  calls.push({ path: apiPath(route), method: req.method(), body: req.postData() ? req.postDataJSON() : undefined });
}

interface AuthStatusOptions {
  passwordSet: boolean;
  authenticated: boolean;
  // How a new install is asked for its first password.
  firstRun?: 'generated' | 'env' | 'none' | 'unavailable';
  // Leave setupComplete out, as older servers and generic mocks do.
  setupComplete?: boolean | null | 'omit';
}

// Body of GET /auth/status for the setup-aware specs.
export function authStatusStub({ passwordSet, authenticated, firstRun, setupComplete = null }: AuthStatusOptions) {
  const base = { passwordSet, authenticated, setupRequired: !passwordSet && firstRun !== undefined };
  const complete = setupComplete === 'omit' ? {} : { setupComplete };
  if (passwordSet || firstRun === undefined) return { ...base, setupAccess: null, setupTokenSource: null, ...complete };
  if (firstRun === 'none') return { ...base, setupAccess: 'none', setupTokenSource: null, ...complete };
  if (firstRun === 'unavailable') return { ...base, setupAccess: 'unavailable', setupTokenSource: null, ...complete };
  return { ...base, setupAccess: 'token', setupTokenSource: firstRun, ...complete };
}
