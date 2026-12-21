import { apiRequest } from './client';
import type { ConnectionTestResult } from './providers';

export type GpodderState = 'off' | 'blocked' | 'idle' | 'pending' | 'error';

export type GpodderBlockedReason =
  | 'not_configured'
  | 'password_unreadable'
  | 'base_url_unset'
  | 'base_url_loopback'
  | 'invalid_server_url';

export type SyncAddress = 'local' | 'remote';

export interface GpodderWritable {
  enabled: boolean;
  serverUrl: string;
  username: string;
  deviceId: string;
  targetDevices: string[];
  syncSubscribed: boolean;
  syncYoutube: boolean;
  syncLocal: boolean;
  syncRecents: boolean;
  replaceOriginals: boolean;
  address: SyncAddress;
  settleSeconds: number;
  fullCheckHours: number;
}

export interface GpodderStatus {
  state: GpodderState;
  blockedReason: GpodderBlockedReason | null;
  lastSuccessAt: string | null;
  lastError: string | null;
  nextAttemptAt: string | null;
  pushed: Record<string, number>;
  warning?: 'culvert_inactive' | null;
}

export interface GpodderSettings extends GpodderWritable {
  passwordConfigured: boolean;
  feedAuthEnabled: boolean;
  status: GpodderStatus;
  defaults: GpodderWritable;
}

// An empty password string clears the saved one; leave the field out to keep it.
export type GpodderSettingsUpdate = Partial<GpodderWritable> & { password?: string };

export interface GpodderDevice {
  id: string;
  caption: string;
  type: string;
}

export interface GpodderSyncResult {
  ran: boolean;
  ok: boolean;
  detail: string;
  devices: Record<string, { added: number; removed: number; error: string | null }>;
}

export const GPODDER_QUERY_KEY = ['gpodderSettings'] as const;
export const GPODDER_DEVICES_QUERY_KEY = ['gpodderDevices'] as const;

export const GPODDER_SETTLE_RANGE: [number, number] = [0, 600];
export const GPODDER_FULL_CHECK_RANGE: [number, number] = [0, 168];
export const GPODDER_MAX_TARGET_DEVICES = 20;

export const getGpodderSettings = () => apiRequest<GpodderSettings>('/settings/gpodder');

export const updateGpodderSettings = (body: GpodderSettingsUpdate) =>
  apiRequest<GpodderSettings>('/settings/gpodder', { method: 'PUT', body });

export const testGpodderConnection = () =>
  apiRequest<ConnectionTestResult>('/settings/gpodder/test', { method: 'POST', body: {} });

export const getGpodderDevices = () =>
  apiRequest<{ devices: GpodderDevice[] }>('/settings/gpodder/devices');

export const syncGpodderNow = () =>
  apiRequest<GpodderSyncResult>('/settings/gpodder/sync', { method: 'POST', body: {} });
