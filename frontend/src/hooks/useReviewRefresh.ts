import { useEffect, useRef, useState } from 'react';
import { previewExportBundle } from '../api/patterns';
import type { BundlePreview, PatternOverride, PatternOverrides, ShareTier } from '../api/patterns';
import { getErrorMessage } from '../api/client';

const REFRESH_DELAY_MS = 400;

// 'applied' put the preview on screen; 'superseded' means a newer edit or leaving the review replaced this check.
export type RecheckResult = 'applied' | 'superseded';

interface Options {
  ids: number[];
  overrides: PatternOverrides;
  onOverrides: (next: PatternOverrides) => void;
  onPreview: (preview: BundlePreview) => void;
  onError: (message: string) => void;
}

// Review-phase state of the export dialog: tier choices and the debounced re-check after an edit.
export function useReviewRefresh({ ids, overrides, onOverrides, onPreview, onError }: Options) {
  const [tiers, setTiers] = useState<Record<number, ShareTier>>({});
  const [refreshing, setRefreshing] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const revision = useRef(0);
  const alive = useRef(true);

  // Set on mount as well as cleared on unmount: React runs the cleanup once between two mounts in development.
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      invalidate();
    };
  }, []);

  // Drops any pending or in-flight check; returns the revision a new check must still match.
  function invalidate() {
    if (timer.current) clearTimeout(timer.current);
    return ++revision.current;
  }

  async function recheck(
    nextOverrides: PatternOverrides = overrides,
    nextTiers: Record<number, ShareTier> = tiers,
    targetIds: number[] = ids,
  ): Promise<RecheckResult> {
    const request = invalidate();
    setRefreshing(true);
    const scoped: PatternOverrides = {};
    for (const id of targetIds) if (nextOverrides[id]) scoped[id] = nextOverrides[id];
    try {
      const result = await previewExportBundle(targetIds, scoped, nextTiers);
      if (!alive.current || revision.current !== request) return 'superseded';
      onPreview(result);
      return 'applied';
    } catch (err) {
      if (alive.current && revision.current === request) throw err;
      return 'superseded';
    } finally {
      if (alive.current && revision.current === request) setRefreshing(false);
    }
  }

  // Tier and sponsor edits change the exact body, so the review asks the server for it again shortly after the last edit.
  function scheduleRefresh(nextOverrides: PatternOverrides, nextTiers: Record<number, ShareTier>) {
    invalidate();
    setRefreshing(true);
    timer.current = setTimeout(() => {
      recheck(nextOverrides, nextTiers)
        .catch((e) => { if (alive.current) onError(getErrorMessage(e, 'Check failed')); });
    }, REFRESH_DELAY_MS);
  }

  function chooseTier(id: number, tier: ShareTier) {
    chooseTiers([id], tier);
  }

  function chooseTiers(ids: number[], tier: ShareTier) {
    const next = { ...tiers };
    for (const id of ids) next[id] = tier;
    setTiers(next);
    scheduleRefresh(overrides, next);
  }

  function editOverride(id: number, next: PatternOverride | undefined) {
    const copy = { ...overrides };
    if (next) copy[id] = next;
    else delete copy[id];
    onOverrides(copy);
    scheduleRefresh(copy, tiers);
  }

  function reset() {
    invalidate();
    setTiers({});
    setRefreshing(false);
  }

  return { tiers, refreshing, alive, recheck, chooseTier, chooseTiers, editOverride, reset };
}
