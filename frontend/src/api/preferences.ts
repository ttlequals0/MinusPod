import { apiRequest } from './client';

export interface UiPreferencesResponse {
  preferences: Record<string, unknown>;
}

// skipAuthRedirect: a missing session or an older server must leave the UI on cached values, not bounce to login.
export const getUiPreferences = () =>
  apiRequest<UiPreferencesResponse>('/settings/preferences', { skipAuthRedirect: true, retry: false });

export const putUiPreferences = (changes: Record<string, unknown>) =>
  apiRequest<UiPreferencesResponse>('/settings/preferences', { method: 'PUT', body: changes, skipAuthRedirect: true });
