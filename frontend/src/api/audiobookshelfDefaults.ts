import type { AudiobookshelfSettings, AudiobookshelfWritable } from './audiobookshelf';

// Dependency-free so the demo fixtures and the Playwright stubs can import it.
export const AUDIOBOOKSHELF_DEFAULTS: AudiobookshelfWritable = {
  enabled: false, serverUrl: '', libraryId: '', folderId: '', syncSubscribed: true, syncYoutube: true,
  syncLocal: false, maxEpisodesToKeep: 0, updateMaxEpisodes: false, enforceEpisodeLimit: false, removeOnDelete: false,
  address: 'local',
};

export const AUDIOBOOKSHELF_OFF: AudiobookshelfSettings = {
  ...AUDIOBOOKSHELF_DEFAULTS,
  apiKeyConfigured: false,
  feedAuthEnabled: false,
  status: { state: 'off', blockedReason: null, enabledAt: null, lastSuccessAt: null, lastError: null, nextAttemptAt: null, counts: { podcasts: 0, episodes: 0 } },
  defaults: AUDIOBOOKSHELF_DEFAULTS,
};
