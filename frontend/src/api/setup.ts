import { apiRequest } from './client';

type BaseUrlSource = 'env' | 'saved' | 'app' | 'default';

export interface SetupState {
  complete: boolean;
  baseUrl: { value: string; source: BaseUrlSource };
  encryptionKey: { source: 'env' | 'generated' | 'none'; backupAcknowledged: boolean };
  llmConfigured: boolean;
}

export const SETUP_STATE_QUERY_KEY = ['setup', 'state'] as const;

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

// True only for a source value the UI knows how to show.
export const isBaseUrlSource = (v: unknown): v is BaseUrlSource => v === 'env' || v === 'saved' || v === 'app' || v === 'default';

function parseSetupState(raw: unknown): SetupState {
  const r = isRecord(raw) ? raw : null;
  const baseUrl = isRecord(r?.baseUrl) ? r.baseUrl : null;
  const key = isRecord(r?.encryptionKey) ? r.encryptionKey : null;
  if (
    typeof r?.complete !== 'boolean' || typeof r.llmConfigured !== 'boolean'
    || typeof baseUrl?.value !== 'string' || !isBaseUrlSource(baseUrl.source)
    || !(key?.source === 'env' || key?.source === 'generated' || key?.source === 'none') || typeof key.backupAcknowledged !== 'boolean'
  ) throw new Error('Unexpected setup state response');
  return raw as SetupState;
}

export async function getSetupState(): Promise<SetupState> {
  // retry: false so a failure settles at once; the gate holds the app behind this call.
  return parseSetupState(await apiRequest<unknown>('/setup/state', { retry: false }));
}

export function saveBaseUrl(baseUrl: string): Promise<{ baseUrl: { value: string; source: 'saved' } }> {
  return apiRequest('/settings/base-url', { method: 'PUT', body: { baseUrl } });
}

// Never cached: callers keep the key in component state only.
export async function getEncryptionKey(): Promise<string> {
  const { key } = await apiRequest<{ key: string }>('/setup/encryption-key', { retry: false });
  return key;
}

export function acknowledgeEncryptionKey(): Promise<{ backupAcknowledged: true }> {
  return apiRequest('/setup/encryption-key/acknowledge', { method: 'POST' });
}

export function completeSetup(): Promise<{ complete: true }> {
  return apiRequest('/setup/complete', { method: 'POST' });
}
