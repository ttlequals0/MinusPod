import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { getSettings } from '../api/settings';
import {
  applyServerDisplayPrefs, hasCachedDisplayPrefs, normalizeDisplayPrefs, useDisplayPrefsSync,
} from '../utils/displayPrefs';

interface DisplayPrefsSync {
  /** False while a browser with no cached prefs waits for the first settings response. */
  ready: boolean;
  /** Changes when a sync replaced prefs that pages already rendered with; use it as a React key. */
  epoch: number;
}

// Copies the date, time and week-start settings into the display-prefs store whenever the settings query
// resolves or refetches. Mounted once, on the authenticated layout. It shares the ['settings'] query with
// the rest of the app, so it adds no request of its own.
export function useSyncDisplayPrefs(enabled = true): DisplayPrefsSync {
  const { data, isError } = useQuery({ queryKey: ['settings'], queryFn: getSettings, enabled });
  const [hadCache] = useState(hasCachedDisplayPrefs);
  const { synced, epoch } = useDisplayPrefsSync();
  useEffect(() => {
    if (!data) return;
    applyServerDisplayPrefs(normalizeDisplayPrefs({
      dateFormat: data.dateFormat?.value ?? data.defaults?.dateFormat,
      timeFormat: data.timeFormat?.value ?? data.defaults?.timeFormat,
      weekStart: data.weekStart?.value ?? data.defaults?.weekStart,
    }));
  }, [data]);
  // A failed settings call must not keep the pages hidden; they fall back to automatic.
  return { ready: !enabled || hadCache || synced || isError, epoch };
}
