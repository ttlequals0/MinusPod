import { apiRequest } from './client';
import type { ListeningSyncRequest, ListeningSyncResponse } from './types';

// skipAuthRedirect: a background save must not bounce the page to login.
export const syncListening = (body: ListeningSyncRequest, keepalive = false) =>
  apiRequest<ListeningSyncResponse>('/listening/sync', { method: 'POST', body, skipAuthRedirect: true, keepalive });
