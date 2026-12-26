import { apiRequest } from './client';
import type { ListeningProgress, ListeningSyncRequest, ListeningSyncResponse } from './types';

// skipAuthRedirect: a background save must not bounce the page to login.
export const getEpisodeListening = (slug: string, episodeId: string, signal?: AbortSignal) =>
  apiRequest<ListeningProgress>(`/feeds/${slug}/episodes/${episodeId}/listening`, {
    signal, retry: false, skipAuthRedirect: true,
  });

export const syncListening = (body: ListeningSyncRequest, keepalive = false) =>
  apiRequest<ListeningSyncResponse>('/listening/sync', { method: 'POST', body, skipAuthRedirect: true, keepalive });
