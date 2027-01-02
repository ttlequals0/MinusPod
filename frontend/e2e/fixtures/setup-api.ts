import type { Page } from '@playwright/test';
import { type Call, apiPath, authStatusStub, fulfillJson, notMocked, recordCall } from './api-mock';
import { settingsFixture } from './settings-page';

export interface SetupState {
  complete: boolean;
  baseUrl: { value: string; source: 'env' | 'saved' | 'app' | 'default' };
  encryptionKey: { source: 'env' | 'generated' | 'none'; backupAcknowledged: boolean };
  llmConfigured: boolean;
}

export const KEY = 'placeholder-encryption-key-0123456789abcdef';

export const baseState = (over: Partial<SetupState> = {}): SetupState => ({
  complete: false,
  baseUrl: { value: 'http://localhost:8000', source: 'default' },
  encryptionKey: { source: 'none', backupAcknowledged: false },
  llmConfigured: true,
  ...over,
});

export interface SetupApiOptions {
  state?: SetupState;
  // A new install that still needs its first password, asked for this way.
  firstRun?: 'generated' | 'env' | 'none';
  saveError?: string;
  // While `failing` is true, encryption key requests fail with a 500; a test flips it to let a retry succeed.
  keyHealth?: { failing: boolean };
  // Hold the encryption key response until this promise settles.
  keyGate?: Promise<void>;
  // Older servers and generic mocks send no setupComplete in /auth/status.
  omitSetupComplete?: boolean;
  // Body of GET /settings/culvert; the default is Culvert off with secret encryption ready.
  culvert?: Record<string, unknown>;
  // GET/PUT /settings/media-address state, and the answer of the test action.
  media?: { value: string | null; source: 'env' | 'saved' | 'none'; sendFeedKeys: boolean; test?: Record<string, unknown> };
}

export const culvertOff = {
  enabled: false, serverUrl: 'https://culvert.example.com', defaultServerUrl: 'https://culvert.example.com', identityExists: false,
  identityState: 'missing', cryptoReady: true, active: false, feedAuthEnabled: true,
  status: { state: 'disabled', lastError: null, lastConnectedAt: null, idleExpiryDays: null, rotationPending: false, addPage: false, expiresAt: null, rotation: null },
};

// Mocked /api/v1 for the setup flow and the Settings rows it adds; returns the recorded calls.
export async function mockSetupApi(page: Page, opts: SetupApiOptions = {}) {
  const state = opts.state ?? baseState();
  const calls: Call[] = [];
  let passwordSet = !opts.firstRun;
  const media = opts.media ?? { value: null, source: 'none' as const, sendFeedKeys: false };
  const mediaState = () => ({ mediaAddress: { value: media.value, source: media.source }, sendFeedKeys: media.sendFeedKeys });
  await page.route('**/api/v1/**', async (route) => {
    const p = apiPath(route);
    const method = route.request().method();
    if (p === '/auth/status') {
      return fulfillJson(route, 200, authStatusStub({
        passwordSet,
        authenticated: passwordSet,
        firstRun: opts.firstRun,
        setupComplete: opts.omitSetupComplete ? 'omit' : passwordSet ? state.complete : null,
      }));
    }
    recordCall(route, calls);
    if (p === '/auth/password' && method === 'PUT') {
      passwordSet = true;
      return fulfillJson(route, 200, {});
    }
    if (!passwordSet) return fulfillJson(route, 503, { error: 'Set the application password before using the API' });
    if (p === '/setup/state') return fulfillJson(route, 200, state);
    if (p === '/system/status') {
      return fulfillJson(route, 200, { settings: { baseUrl: state.baseUrl.value, baseUrlSource: state.baseUrl.source } });
    }
    if (p === '/settings/base-url' && method === 'PUT') {
      if (opts.saveError) return fulfillJson(route, 400, { error: opts.saveError });
      state.baseUrl = { value: route.request().postDataJSON().baseUrl, source: 'saved' };
      return fulfillJson(route, 200, { baseUrl: state.baseUrl });
    }
    if (p === '/settings/media-address' && method === 'GET') return fulfillJson(route, 200, mediaState());
    if (p === '/settings/media-address' && method === 'PUT') {
      const body = route.request().postDataJSON();
      if ('mediaAddress' in body) {
        if (!('sendFeedKeys' in body) && (body.mediaAddress ? new URL(body.mediaAddress).origin : '') !== (media.value ? new URL(media.value).origin : '')) media.sendFeedKeys = false;
        media.value = body.mediaAddress || null;
        media.source = media.value ? 'saved' : 'none';
      }
      if ('sendFeedKeys' in body) media.sendFeedKeys = body.sendFeedKeys;
      return fulfillJson(route, 200, mediaState());
    }
    if (p === '/settings/media-address/test') return fulfillJson(route, 200, media.test ?? { result: 'ok', differs: [] });
    if (p === '/setup/encryption-key') {
      await opts.keyGate;
      if (opts.keyHealth?.failing) return fulfillJson(route, 500, { error: 'Could not read the key' });
      return fulfillJson(route, 200, { key: KEY });
    }
    if (p === '/setup/encryption-key/acknowledge') {
      state.encryptionKey.backupAcknowledged = true;
      return fulfillJson(route, 200, { backupAcknowledged: true });
    }
    if (p === '/setup/complete') {
      state.complete = true;
      return fulfillJson(route, 200, { complete: true });
    }
    if (p === '/settings/culvert') return fulfillJson(route, 200, opts.culvert ?? culvertOff);
    if (p === '/settings/culvert/enable') return fulfillJson(route, 200, { ...culvertOff, enabled: true, active: true, identityExists: true });
    if (p === '/settings') return fulfillJson(route, 200, settingsFixture());
    return notMocked(route);
  });
  return calls;
}
