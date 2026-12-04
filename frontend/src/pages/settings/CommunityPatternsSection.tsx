import { useEffect, useId, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import { SkeletonRows } from '../../components/Skeleton';
import Checkbox from '../../components/Checkbox';
import AdSieveConsentOptions from '../../components/AdSieveConsentOptions';
import { ConfirmModal } from '../../components/Modal';
import { ApiError, getApiErrorCode, getErrorMessage } from '../../api/client';
import ToggleSwitch from '../../components/ToggleSwitch';
import {
  COMMUNITY_SYNC_KEY,
  invalidateCommunitySync,
  startCommunitySync,
  updateCommunitySyncSettings,
  purgeAllCommunityPatterns,
  type CommunityConsent,
  type CommunitySyncFrequency,
} from '../../api/community';
import { getSystemStatus } from '../../api/settings';
import { invalidatePatternLists } from '../../api/patternQueries';
import { SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS, type SegmentCategory } from '../../utils/segmentCategory';
import { formatDateTime, plural } from '../../utils/format';
import { useCommunitySyncStatus } from '../../hooks/useCommunitySyncStatus';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import SavedBadge from './SavedBadge';
import CommunitySnapshotList from './CommunitySnapshotList';
import AdSieveIdentity from './AdSieveIdentity';
import { btnBase, btnLg, btnSecondary, btnDestructive, btnDestructiveOutline } from '../../components/buttonStyles';
import { subHeading } from '../../components/pageStyles';
import { inputBase, labelBase, selectBase, underToggle } from '../../components/fieldStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { serverSide } from '../../utils/contractVersion';

const SYNC_PENDING_POLL_MS = 3000;
const PAUSE_ADVICE = { newer: ' Update MinusPod.', older: ' The server needs an update.', none: '' };

function syncErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    const code = getApiErrorCode(error);
    if (code === 'consent_required') return 'Choose Receive patterns before syncing.';
    if (code === 'sync_in_progress') return 'A sync is already running.';
    if (error.status === 429) return 'Sync now is limited to 6 times an hour. Try again later.';
  }
  return getErrorMessage(error, 'Could not start a sync.');
}

const explicitPort = (url: string) => /^[a-z][a-z0-9+.-]*:\/\/(?:[^/?#@]*@)?(?:\[[^\]]*\]|[^/?#:]*):(\d+)/i.exec(url)?.[1] ?? '';

// Mirrors the server's same_server check (scheme, host and port); null when the URL cannot be parsed.
function describeServerChange(current: string, next: string): { host: string; sameHost: boolean } | null {
  try {
    const to = new URL(next);
    const from = new URL(current);
    const sameHost = to.protocol === from.protocol && to.hostname === from.hostname
      && explicitPort(next) === explicitPort(current);
    return { host: to.host, sameHost };
  } catch {
    return null;
  }
}

function CommunityPatternsSection() {
  const qc = useQueryClient();
  const { data, isLoading, consent } = useCommunitySyncStatus({
    refetchInterval: (status) => (status?.running ? SYNC_PENDING_POLL_MS : 60_000),
  });
  const { data: system } = useQuery({ queryKey: ['status'], queryFn: getSystemStatus });
  const urlId = useId();
  const freqId = useId();

  const [urlDraft, setUrlDraft] = useState<string | null>(null);
  const [catDraft, setCatDraft] = useState<SegmentCategory[] | null>(null);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [serverChange, setServerChange] = useState<{ url: string; host: string; sameHost: boolean } | null>(null);
  const [confirmPurge, setConfirmPurge] = useState(false);
  const [purgeResult, setPurgeResult] = useState<string | null>(null);

  const receiving = consent === 'receive' || consent === 'contribute';
  const running = data?.running ?? false;
  const url = urlDraft ?? data?.serverUrl ?? '';
  const categories = catDraft ?? (data?.categories as SegmentCategory[] | undefined) ?? SEGMENT_CATEGORIES;
  const categoriesDirty = !!data && catDraft !== null
    && (catDraft.length !== data.categories.length || catDraft.some((c) => !data.categories.includes(c)));
  useUnsavedChanges(categoriesDirty || (!!data && urlDraft !== null && urlDraft !== data.serverUrl));

  const refresh = () => invalidateCommunitySync(qc);

  // A new last-success time means a sync finished, even one that began and ended between two polls.
  const lastSuccess = useRef<string | null | undefined>(undefined);
  const syncedAt = data ? data.lastSuccessAt : undefined;
  useEffect(() => {
    if (syncedAt === undefined) return;
    if (lastSuccess.current !== undefined && lastSuccess.current !== syncedAt) {
      invalidatePatternLists(qc);
      qc.invalidateQueries({ queryKey: COMMUNITY_SYNC_KEY });
    }
    lastSuccess.current = syncedAt;
  }, [syncedAt, qc]);

  const save = useMutation({
    mutationFn: (args: Parameters<typeof updateCommunitySyncSettings>[0]) => updateCommunitySyncSettings(args),
    onSuccess: () => { setMessage({ ok: true, text: 'Saved' }); refresh(); },
    onError: (e: unknown) => setMessage({ ok: false, text: getErrorMessage(e, 'Could not save settings.') }),
  });
  const saveConsent = (value: CommunityConsent) => { setMessage(null); save.mutate({ consent: value }); };
  const saveUrl = useMutation({
    mutationFn: (serverUrl: string) => updateCommunitySyncSettings({ serverUrl }),
    onSuccess: () => { setUrlDraft(null); setMessage({ ok: true, text: 'Saved' }); refresh(); },
    onError: (e: unknown) => setMessage({ ok: false, text: getErrorMessage(e, 'Could not save the server URL.') }),
  });
  const saveCategories = useMutation({
    mutationFn: (list: SegmentCategory[]) => updateCommunitySyncSettings({ categories: list }),
    onSuccess: () => { setCatDraft(null); setMessage({ ok: true, text: 'Saved' }); refresh(); },
    onError: (e: unknown) => setMessage({ ok: false, text: getErrorMessage(e, 'Could not save categories.') }),
  });

  const setMatching = useMutation({
    mutationFn: (value: boolean) => updateCommunitySyncSettings({ communityPatternsMatchingEnabled: value }),
    onSuccess: refresh,
  });
  const matching = setMatching.isPending ? setMatching.variables : (data?.communityPatternsMatchingEnabled ?? true);

  const syncNow = useMutation({
    mutationFn: () => startCommunitySync(),
    onSuccess: () => { refresh(); invalidatePatternLists(qc); },
    onError: (e: unknown) => {
      if (getApiErrorCode(e) === 'sync_in_progress') refresh();
    },
  });

  const purge = useMutation({
    mutationFn: purgeAllCommunityPatterns,
    onSuccess: (res) => {
      const back = res.comesBack
        ? ` They come back at the next sync${res.nextSyncAt ? `, ${formatDateTime(res.nextSyncAt)}` : ''}.`
        : ' They stay gone while receiving is off.';
      setPurgeResult(`Removed ${plural(res.deleted, 'AdSieve pattern')}.${back}`);
      setConfirmPurge(false);
      invalidatePatternLists(qc);
      refresh();
    },
    onError: (e: unknown) =>
      setPurgeResult(e instanceof Error ? `Could not remove patterns: ${e.message}` : 'Could not remove patterns.'),
  });

  function toggleCategory(cat: SegmentCategory) {
    setCatDraft(categories.includes(cat) ? categories.filter((c) => c !== cat) : [...categories, cat]);
  }

  const holdUntil = system?.patternServer?.holdUntil ?? null;
  const holdActive = !!holdUntil;
  const lastChanged = data?.lastChanged;

  return (
    <CollapsibleSection title="AdSieve (Beta)" anchorId="adsieve">
      {isLoading || !data ? (
        <SkeletonRows count={3} />
      ) : (
        <div className="space-y-4">
          <div className="space-y-2">
            <p className="text-sm text-muted-foreground">
              AdSieve is a shared set of ad patterns. {consent === null
                ? 'Nothing is sent to AdSieve until you choose.'
                : 'Choose what this instance does with it.'}
            </p>
            <DemoDisabled>
              <AdSieveConsentOptions
                name="adsieve-consent"
                value={consent}
                onChange={saveConsent}
                cryptoReady={data.cryptoReady}
                disabled={save.isPending}
              />
            </DemoDisabled>
            {data.writesPaused && (
              <p role="status" className="text-sm text-warning">
                Submitting and voting are paused: the AdSieve server uses API version {data.writesPaused.server} and this
                MinusPod expects {data.writesPaused.pinned}.{PAUSE_ADVICE[serverSide(data.writesPaused.server, data.writesPaused.pinned) ?? 'none']} Patterns still sync.
              </p>
            )}
            {message && (
              message.ok
                ? <SavedBadge />
                : <p role="alert" className="text-sm text-destructive">{message.text}</p>
            )}
          </div>

          <div className="pt-3 border-t border-border space-y-2">
            <label htmlFor={urlId} className={labelBase}>Server URL</label>
            <div className="flex flex-wrap items-center gap-2">
              <input
                id={urlId}
                type="url"
                className={`${inputBase} min-w-0 flex-1 basis-64 max-w-md`}
                value={url}
                onChange={(e) => setUrlDraft(e.target.value)}
              />
              <DemoDisabled>
                <button
                  type="button"
                  className={`${btnBase} ${btnSecondary}`}
                  disabled={saveUrl.isPending || url.trim() === '' || url === data.serverUrl}
                  onClick={() => {
                    const next = url.trim();
                    const change = describeServerChange(data.serverUrl, next);
                    if (change) setServerChange({ url: next, ...change });
                    else saveUrl.mutate(next);
                  }}
                >
                  {saveUrl.isPending ? 'Saving...' : 'Save URL'}
                </button>
              </DemoDisabled>
            </div>
            {serverChange && (
              <ConfirmModal
                title="Change the AdSieve server?"
                confirmLabel="Change server"
                busyLabel="Saving..."
                destructive={false}
                pending={saveUrl.isPending}
                onCancel={() => setServerChange(null)}
                onConfirm={() => saveUrl.mutate(serverChange.url, { onSettled: () => setServerChange(null) })}
              >
                {consent === 'contribute' && !serverChange.sameHost ? (
                  <p>
                    Your instance ID will be sent to {serverChange.host} with your next vote or submission.
                    {' '}Patterns download again from the new server, and votes and submissions that have not been sent are discarded.
                  </p>
                ) : (
                  <p>
                    Patterns download again from {serverChange.host}.
                    {!serverChange.sameHost && ' Patterns the new server does not list are removed at the next sync, except ones you protected or edited.'}
                  </p>
                )}
              </ConfirmModal>
            )}
            <p className="text-sm text-muted-foreground">
              Changing the server discards votes and submissions that have not been sent, and downloads the patterns again.
            </p>
          </div>

          <div className="pt-3 border-t border-border space-y-3">
            {receiving && (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <label htmlFor={freqId} className="text-sm font-medium text-foreground">Sync</label>
                  <DemoDisabled>
                    <select
                      id={freqId}
                      className={`${selectBase} w-auto`}
                      value={data.frequency}
                      onChange={(e) => save.mutate({ frequency: e.target.value as CommunitySyncFrequency })}
                      disabled={save.isPending}
                    >
                      <option value="daily">Daily</option>
                      <option value="weekly">Weekly</option>
                    </select>
                  </DemoDisabled>
                </div>
                <div className="text-sm text-muted-foreground">
                  <div>
                    <span className="font-medium text-foreground">Last sync:</span>{' '}
                    {formatDateTime(data.lastSuccessAt ?? data.lastRun)}
                    {lastChanged != null && data.lastSuccessAt ? `, ${plural(lastChanged, 'pattern')} changed` : ''}
                  </div>
                  <div>
                    <span className="font-medium text-foreground">Next sync:</span> {formatDateTime(data.nextSyncAt)}
                  </div>
                  {data.lastError && (
                    <div className="text-destructive">
                      <span className="font-medium">Last error:</span> {data.lastError}
                    </div>
                  )}
                </div>
                {holdActive && (
                  <p role="status" className="text-sm text-warning">
                    AdSieve rate limit. Votes and submissions resume {formatDateTime(holdUntil)}. Syncing and episode processing carry on.
                  </p>
                )}
              </>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => syncNow.mutate()}
                  disabled={!receiving || syncNow.isPending || running}
                  className={`${btnLg} ${btnSecondary}`}
                >
                  {syncNow.isPending || running ? 'Syncing...' : 'Sync now'}
                </button>
              </DemoDisabled>
              {running && <span role="status" className="text-sm text-muted-foreground">Sync in progress.</span>}
              {!receiving && <span className="text-sm text-muted-foreground">Choose Receive patterns to sync.</span>}
              {syncNow.isError && (
                <span role="alert" className="text-sm text-destructive">{syncErrorText(syncNow.error)}</span>
              )}
            </div>
          </div>

          {receiving && (
            <div className="pt-3 border-t border-border space-y-2">
              <h4 className={subHeading}>What to sync</h4>
              <p className="text-sm text-muted-foreground">
                Category changes take effect at the next sync. Unchecked categories are turned off; checking them again
                restores them. Your own patterns are kept.
              </p>
              <div className="grid grid-cols-1 min-[380px]:grid-cols-2 sm:grid-cols-3 gap-2">
                {SEGMENT_CATEGORIES.map((cat) => (
                  <Checkbox
                    key={cat}
                    checked={categories.includes(cat)}
                    onChange={() => toggleCategory(cat)}
                    label={`${SEGMENT_CATEGORY_LABELS[cat]} (${data.categoryBreakdown?.[cat] ?? 0})`}
                  />
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <DemoDisabled>
                  <button
                    type="button"
                    className={`${btnBase} ${btnSecondary}`}
                    disabled={!categoriesDirty || categories.length === 0 || saveCategories.isPending}
                    onClick={() => saveCategories.mutate(categories)}
                  >
                    {saveCategories.isPending ? 'Saving...' : 'Save categories'}
                  </button>
                </DemoDisabled>
                {categoriesDirty && (
                  <button type="button" className={`${btnBase} ${btnSecondary}`} onClick={() => setCatDraft(null)}>
                    Discard
                  </button>
                )}
              </div>
            </div>
          )}

          <div className="pt-3 border-t border-border space-y-2">
            <label className="flex items-center gap-3 cursor-pointer">
              <DemoDisabled>
                <ToggleSwitch
                  checked={matching}
                  onChange={(v) => setMatching.mutate(v)}
                  disabled={setMatching.isPending}
                  ariaLabel="Use AdSieve patterns to find ads"
                />
              </DemoDisabled>
              <span className="text-sm font-medium text-foreground">Use AdSieve patterns to find ads</span>
            </label>
            <p className={`text-sm text-muted-foreground ${underToggle}`}>
              When off, AdSieve patterns stay but are not matched. Applies from the next episode.
            </p>
            {setMatching.isError && (
              <p className="text-sm text-destructive">{getErrorMessage(setMatching.error, 'Could not change this setting.')}</p>
            )}
          </div>

          {consent === 'contribute' && <AdSieveIdentity settings={data} />}

          <CommunitySnapshotList />

          <div className="pt-3 border-t border-border space-y-2">
            <h4 className={subHeading}>Remove all AdSieve patterns</h4>
            <p className="text-sm text-muted-foreground">
              Deletes every AdSieve pattern on this instance, including protected ones, and the sync history.
              Your own patterns are kept.
            </p>
            {confirmPurge && (
              <p className="text-sm text-foreground" data-testid="purge-comes-back">
                {receiving
                  ? `The next sync downloads the current AdSieve patterns again${data.nextSyncAt ? `, ${formatDateTime(data.nextSyncAt)}` : ''}.`
                  : 'Receiving is off, so they do not come back until you turn it on.'}
              </p>
            )}
            {confirmPurge ? (
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => purge.mutate()}
                  disabled={purge.isPending}
                  className={`${btnBase} ${btnDestructive}`}
                >
                  {purge.isPending ? 'Removing...' : 'Remove all patterns'}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmPurge(false)}
                  disabled={purge.isPending}
                  className={`${btnBase} ${btnSecondary}`}
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => { setPurgeResult(null); setConfirmPurge(true); }}
                className={`${btnBase} ${btnDestructiveOutline}`}
              >
                Remove all AdSieve patterns
              </button>
            )}
            {purgeResult && (
              <p className={`text-sm ${purgeResult.startsWith('Could not remove patterns') ? 'text-destructive' : 'text-success'}`}>
                {purgeResult}
              </p>
            )}
          </div>
        </div>
      )}
    </CollapsibleSection>
  );
}

export default CommunityPatternsSection;
