import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getUiPreferences, type UiPreferencesResponse } from '../api/preferences';
import { IS_DEMO } from '../demo/flag';
import {
  DEFAULT_UI_PREFS, applyServerUiPrefs, clearLegacyUiPrefs, getUiPrefsWriteVersion,
  hasCachedUiPrefs, markUiPrefsHydrated, normalizeUiPrefs, onUiPrefsPutSuccess,
  readLegacyUiPrefs, uploadUiPrefs, type UiPrefKey, type UiPrefs,
} from '../utils/uiPrefs';

const keysOf = (prefs: Partial<UiPrefs>) => Object.keys(prefs) as UiPrefKey[];

// Tracks the local write revision captured before each GET started.
const fetchedVersions = new WeakMap<UiPreferencesResponse, number>();

// First sync in a browser with no cache: legacy per-key values go up only while the server holds nothing, so a
// second browser with different values cannot overwrite a server that already has choices.
async function migrate(server: UiPrefs, fetchedAt?: number): Promise<boolean> {
  const legacy = readLegacyUiPrefs();
  const serverIsDefault = keysOf(DEFAULT_UI_PREFS).every((k) => server[k] === DEFAULT_UI_PREFS[k]);
  const upload: Record<string, unknown> = {};
  if (serverIsDefault) {
    for (const k of keysOf(legacy)) {
      const writtenSinceFetch = fetchedAt !== undefined && getUiPrefsWriteVersion(k) > fetchedAt;
      if (!writtenSinceFetch && legacy[k] !== DEFAULT_UI_PREFS[k]) upload[k] = legacy[k];
    }
  }
  if (Object.keys(upload).length === 0) {
    applyServerUiPrefs(server, fetchedAt);
    clearLegacyUiPrefs();
    return true;
  }
  // A failed upload keeps the legacy keys and writes no cache, so the next load tries again.
  if (!(await uploadUiPrefs(upload as Partial<UiPrefs>))) return false;
  applyServerUiPrefs({ ...server, ...upload } as UiPrefs, fetchedAt);
  clearLegacyUiPrefs();
  return true;
}

// Copies the server-held UI preferences into the store whenever the query resolves. It never holds back
// rendering: pages use the cache or defaults until the answer arrives, and a failed call changes nothing.
export function useSyncUiPrefs(enabled = true): void {
  const active = enabled && !IS_DEMO;
  const queryClient = useQueryClient();
  const selfWrittenRef = useRef<UiPreferencesResponse | null>(null);
  const { data, isError } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: async () => {
      const version = getUiPrefsWriteVersion();
      const res = await getUiPreferences();
      fetchedVersions.set(res, version);
      return res;
    },
    enabled: active,
    retry: false,
    // Sharing would swap the queryFn object, losing its WeakMap version entry.
    structuralSharing: false,
  });
  const [hadCache] = useState(hasCachedUiPrefs);
  const migrationRef = useRef<'idle' | 'running' | 'done'>('idle');

  useEffect(() => {
    if (!active) return;
    return onUiPrefsPutSuccess((_confirmed, batch) => {
      queryClient.setQueryData<UiPreferencesResponse>(['ui-preferences'], (old) => {
        if (!old) return old;
        const next: UiPreferencesResponse = { preferences: { ...old.preferences, ...batch } };
        selfWrittenRef.current = next;
        return next;
      });
    });
  }, [active, queryClient]);

  useEffect(() => {
    if (!active) return;
    if (isError) {
      markUiPrefsHydrated();
      return;
    }
    if (!data || data === selfWrittenRef.current) return;
    const fetchedAt = fetchedVersions.get(data);
    const server = normalizeUiPrefs(data.preferences);
    if (!hadCache && migrationRef.current !== 'done') {
      if (migrationRef.current === 'running') return;
      migrationRef.current = 'running';
      void migrate(server, fetchedAt).then((done) => {
        migrationRef.current = done ? 'done' : 'idle';
        if (!done) markUiPrefsHydrated();
      });
    } else {
      applyServerUiPrefs(server, fetchedAt);
    }
  }, [active, data, isError, hadCache]);
}
