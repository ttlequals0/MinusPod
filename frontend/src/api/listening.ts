import { apiRequest } from './client';
import type { ListeningSyncRequest, ListeningSyncResponse } from './types';

// skipAuthRedirect: a background save must not bounce the page to login.
export const syncListening = (body: ListeningSyncRequest, keepalive = false) =>
  apiRequest<ListeningSyncResponse>('/listening/sync', { method: 'POST', body, skipAuthRedirect: true, keepalive });

export const clearListening = (slug?: string) => {
  const query = slug ? `?${new URLSearchParams({ slug })}` : '';
  return apiRequest<{ cleared: number }>(`/listening${query}`, { method: 'DELETE' });
};
