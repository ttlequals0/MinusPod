import type { QueryClient } from '@tanstack/react-query';
import { apiRequest } from './client';
import { SETUP_STATE_QUERY_KEY } from './setup';
import { GPODDER_QUERY_KEY } from './gpodder';
import { AUDIOBOOKSHELF_QUERY_KEY } from './audiobookshelf';

export type CulvertState =
  | 'disabled'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'offline'
  | 'limited'
  | 'address_lost'
  | 'secret_rejected'
  | 'in_use_elsewhere'
  | 'version_not_supported'
  | 'unknown';

export type CulvertIdentityState = 'ok' | 'missing' | 'partial' | 'unreadable';

export interface CulvertRotation {
  status: 'pending' | 'running' | 'done';
  outcome: 'rotated' | 'failed' | 'not_connected' | 'busy' | 'unknown' | null;
  reason: string | null;
  requestedAt: string;
  finishedAt: string | null;
}

export interface CulvertStatus {
  state: CulvertState;
  lastError: string | null;
  lastConnectedAt: string | null;
  idleExpiryDays: number | null;
  rotationPending: boolean;
  addPage: boolean;
  expiresAt: string | null;
  rotation: CulvertRotation | null;
}

export interface CulvertSettings {
  enabled: boolean;
  serverUrl: string;
  defaultServerUrl: string;
  identityExists: boolean;
  identityState: CulvertIdentityState;
  cryptoReady: boolean;
  active: boolean;
  feedAuthEnabled: boolean;
  status: CulvertStatus;
  feedAuthTurnedOn?: boolean;
}

export const CULVERT_QUERY_KEY = ['culvertSettings'] as const;

export function invalidateCulvertDependents(queryClient: QueryClient) {
  for (const queryKey of [['feeds'], ['feed'], ['settings'], ['episode'], ['status'], SETUP_STATE_QUERY_KEY, GPODDER_QUERY_KEY, AUDIOBOOKSHELF_QUERY_KEY]) {
    void queryClient.invalidateQueries({ queryKey });
  }
}

// Statuses that change while a person watches; the rest of the state only changes on their own action.
const BUSY_STATES: ReadonlySet<CulvertState> = new Set(['connecting', 'reconnecting']);

export function isRotating(rotation: CulvertRotation | null | undefined): boolean {
  return rotation?.status === 'pending' || rotation?.status === 'running';
}

export function culvertRefetchInterval(data: CulvertSettings | undefined): number | false {
  if (!data?.enabled) return false;
  return isRotating(data.status.rotation) || BUSY_STATES.has(data.status.state) ? 2_000 : 15_000;
}

export const getCulvertSettings = () => apiRequest<CulvertSettings>('/settings/culvert');

export const enableCulvert = () => apiRequest<CulvertSettings>('/settings/culvert/enable', { method: 'POST', body: {} });

export const disableCulvert = () => apiRequest<CulvertSettings>('/settings/culvert/disable', { method: 'POST', body: {} });

export const setCulvertServerUrl = (serverUrl: string, confirm = false) =>
  apiRequest<CulvertSettings>('/settings/culvert/server-url', { method: 'PUT', body: { serverUrl, confirm } });

export const resetCulvertAddress = () =>
  apiRequest<CulvertSettings>('/settings/culvert/reset-address', { method: 'POST', body: { confirm: true } });

export const rotateCulvertSecret = () =>
  apiRequest<CulvertSettings & { accepted: true }>('/settings/culvert/rotate-secret', { method: 'POST', body: {} });
