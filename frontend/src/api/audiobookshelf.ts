import { apiRequest } from './client';
import type { ConnectionTestResult } from './providers';
import type { SyncAddress } from './gpodder';

export type AudiobookshelfState = 'off' | 'blocked' | 'error' | 'pending' | 'idle';

export type AudiobookshelfBlockedReason =
  | 'not_configured'
  | 'invalid_server_url'
  | 'base_url_unset'
  | 'token_unreadable';

export interface AudiobookshelfWritable {
  enabled: boolean;
  serverUrl: string;
  libraryId: string;
  folderId: string;
  syncSubscribed: boolean;
  syncYoutube: boolean;
  syncLocal: boolean;
  maxEpisodesToKeep: number;
  updateMaxEpisodes: boolean;
  enforceEpisodeLimit: boolean;
  removeOnDelete: boolean;
  address: SyncAddress;
}

export interface AudiobookshelfStatus {
  state: AudiobookshelfState;
  blockedReason: AudiobookshelfBlockedReason | null;
  enabledAt: string | null;
  lastSuccessAt: string | null;
  lastError: string | null;
  nextAttemptAt: string | null;
  counts: { podcasts: number; episodes: number };
  warning?: 'culvert_inactive' | null;
}

export interface AudiobookshelfSettings extends AudiobookshelfWritable {
  apiKeyConfigured: boolean;
  feedAuthEnabled: boolean;
  status: AudiobookshelfStatus;
  defaults: AudiobookshelfWritable;
}

// A string sets the API key; null or an empty string clears it; leave the field out to keep it.
export type AudiobookshelfSettingsUpdate = Partial<AudiobookshelfWritable> & { apiKey?: string | null };

export interface AudiobookshelfLibrary {
  id: string;
  name: string;
  folders: { id: string; path: string }[];
}

export interface AudiobookshelfSyncResult {
  ran: boolean;
  ok: boolean;
  detail: string;
  created: number;
  pushed: number;
  updated: number;
  removed: number;
  trimmed: number;
}

export const AUDIOBOOKSHELF_QUERY_KEY = ['audiobookshelfSettings'] as const;
export const AUDIOBOOKSHELF_LIBRARIES_QUERY_KEY = ['audiobookshelfLibraries'] as const;

export const AUDIOBOOKSHELF_MAX_EPISODES_RANGE: [number, number] = [0, 1000];

export const getAudiobookshelfSettings = () => apiRequest<AudiobookshelfSettings>('/settings/audiobookshelf');

export const updateAudiobookshelfSettings = (body: AudiobookshelfSettingsUpdate) =>
  apiRequest<AudiobookshelfSettings>('/settings/audiobookshelf', { method: 'PUT', body });

export const testAudiobookshelfConnection = () =>
  apiRequest<ConnectionTestResult>('/settings/audiobookshelf/test', { method: 'POST', body: {} });

export const getAudiobookshelfLibraries = () =>
  apiRequest<{ libraries: AudiobookshelfLibrary[] }>('/settings/audiobookshelf/libraries');

export const syncAudiobookshelfNow = () =>
  apiRequest<AudiobookshelfSyncResult>('/settings/audiobookshelf/sync', { method: 'POST', body: {} });
