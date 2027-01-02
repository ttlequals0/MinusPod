import { apiRequest } from './client';

export interface ClientProfile {
  id: number;
  username: string;
  displayName: string;
  createdAt: number;
  deviceCount: number;
  requestsToday: number;
}

export const profileLabel = (p: Pick<ClientProfile, 'username' | 'displayName'>) => p.displayName || p.username;

export interface ClientDevice {
  deviceId: string;
  type: 'device' | 'gpodder_app';
  name: string;
  appId?: string | null;
  appVersion?: string | null;
  createdAt: number;
  lastSeenAt: number | null;
  pairedBy: { source: 'web_ui' | 'device' | 'migration'; deviceId?: string | null; deviceName?: string | null };
}

export interface PairingCode {
  username: string;
  pin: string;
  qrPayload: { v: number; serverId: string; addresses: string[]; qrToken: string };
  expiresAt: number;
}

export interface ClientLimits {
  profiles: number;
  devicesPerProfile: number;
  itemsPerProfile: number;
  itemBytesPerProfile: number;
  statisticsRowsPerProfile: number;
  eventRetentionDays: number;
  pairingCodeMinutes: number;
  pairingPinAttempts: number;
  requestsPerDay: number;
  latestPerRequest: number;
  newFeedsPerDay: number;
}

export interface ClientSettings {
  serverName: string;
  addresses: string[];
  addressesAreDefault: boolean;
  limits: ClientLimits;
  retentionProtectInUse?: boolean;
  retentionProtectDays?: number;
}

export const PROFILES_QUERY_KEY = ['client-profiles'] as const;
export const CLIENT_SETTINGS_QUERY_KEY = ['client-settings'] as const;
export const devicesQueryKey = (profileId: number) => ['client-devices', profileId] as const;

export async function listProfiles(): Promise<ClientProfile[]> {
  return (await apiRequest<{ profiles: ClientProfile[] }>('/profiles')).profiles;
}

export async function createProfile(username: string, displayName: string): Promise<ClientProfile> {
  return apiRequest<ClientProfile>('/profiles', { method: 'POST', body: { username, displayName } });
}

export async function updateProfile(id: number, changes: { username?: string; displayName?: string }): Promise<ClientProfile> {
  return apiRequest<ClientProfile>(`/profiles/${id}`, { method: 'PATCH', body: changes });
}

export async function resetProfileRequests(id: number): Promise<ClientProfile> {
  return apiRequest<ClientProfile>(`/profiles/${id}/requests/reset`, { method: 'POST' });
}

export async function deleteProfile(id: number) {
  return apiRequest<void>(`/profiles/${id}`, { method: 'DELETE' });
}

export async function clearProfileListening(profileId: number) {
  return apiRequest<void>(`/profiles/${profileId}/listening`, { method: 'DELETE' });
}

export async function listDevices(profileId: number): Promise<ClientDevice[]> {
  return (await apiRequest<{ devices: ClientDevice[] }>(`/profiles/${profileId}/devices`)).devices;
}

export async function removeDevice(profileId: number, deviceId: string, withPaired: boolean) {
  return apiRequest<{ removed: number; pairedDevices: ClientDevice[] }>(
    `/profiles/${profileId}/devices/${encodeURIComponent(deviceId)}?withPaired=${withPaired}`,
    { method: 'DELETE' },
  );
}

export async function removeAllDevices(profileId: number) {
  return apiRequest<{ removed: number }>(`/profiles/${profileId}/devices`, { method: 'DELETE' });
}

export async function startPairing(profileId: number): Promise<PairingCode> {
  return apiRequest<PairingCode>(`/profiles/${profileId}/pairing`, { method: 'POST' });
}

export async function getClientSettings(): Promise<ClientSettings> {
  return apiRequest<ClientSettings>('/settings/client');
}

export async function updateClientSettings(changes: {
  serverName?: string;
  addresses?: string[];
  limits?: Partial<ClientLimits>;
  retentionProtectInUse?: boolean;
  retentionProtectDays?: number;
}): Promise<ClientSettings> {
  return apiRequest<ClientSettings>('/settings/client', { method: 'PUT', body: changes });
}
