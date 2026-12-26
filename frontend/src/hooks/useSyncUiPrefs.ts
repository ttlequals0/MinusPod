import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getUiPreferences } from '../api/preferences';
import { IS_DEMO } from '../demo/flag';
import {
  DEFAULT_UI_PREFS, applyServerUiPrefs, clearLegacyUiPrefs, hasCachedUiPrefs, normalizeUiPrefs,
  readLegacyUiPrefs, uploadUiPrefs, type UiPrefKey, type UiPrefs,
} from '../utils/uiPrefs';

const keysOf = (prefs: Partial<UiPrefs>) => Object.keys(prefs) as UiPrefKey[];

// First sync in a browser with no cache: legacy per-key values go up only while the server holds nothing, so a
// second browser with different values cannot overwrite a server that already has choices.
async function migrate(server: UiPrefs): Promise<boolean> {
  const legacy = readLegacyUiPrefs();
  const serverIsDefault = keysOf(DEFAULT_UI_PREFS).every((k) => server[k] === DEFAULT_UI_PREFS[k]);
  const upload: Record<string, unknown> = {};
  if (serverIsDefault) {
    for (const k of keysOf(legacy)) if (legacy[k] !== DEFAULT_UI_PREFS[k]) upload[k] = legacy[k];
  }
  if (Object.keys(upload).length === 0) {
    applyServerUiPrefs(server);
    clearLegacyUiPrefs();
    return true;
  }
  // A failed upload keeps the legacy keys and writes no cache, so the next load tries again.
  if (!(await uploadUiPrefs(upload as Partial<UiPrefs>))) return false;
  applyServerUiPrefs({ ...server, ...upload } as UiPrefs);
  clearLegacyUiPrefs();
  return true;
}

// Copies the server-held UI preferences into the store whenever the query resolves. It never holds back
// rendering: pages use the cache or defaults until the answer arrives, and a failed call changes nothing.
export function useSyncUiPrefs(enabled = true): void {
  const active = enabled && !IS_DEMO;
  const { data } = useQuery({
    queryKey: ['ui-preferences'], queryFn: getUiPreferences, enabled: active, retry: false,
  });
  const [hadCache] = useState(hasCachedUiPrefs);
  const migrated = useRef(false);
  useEffect(() => {
    if (!data) return;
    const server = normalizeUiPrefs(data.preferences);
    if (!hadCache && !migrated.current) {
      migrated.current = true;
      void migrate(server).then((done) => { migrated.current = done; });
    } else {
      applyServerUiPrefs(server);
    }
  }, [data, hadCache]);
}
