import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { formatDateTime } from '../../utils/format';
import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import CollapsibleSection, {
  useCollapsibleOpen, useSectionVisible,
} from '../../components/CollapsibleSection';
import NumberInput from '../../components/NumberInput';
import ToggleSwitch from '../../components/ToggleSwitch';
import {
  getOfflineQueueSettings,
  getProviderBudget,
  getProviderBudgetCurrencies,
  getProviderBudgetRate,
  updateOfflineQueueSettings,
  updateProviderBudget,
  getRateLimitHoldSettings,
  updateRateLimitHoldSettings,
  resetRateLimitHold,
  type ProviderBudget,
} from '../../api/settings';
import { SkeletonRows } from '../../components/Skeleton';
import SavedBadge from './SavedBadge';
import ProcessingScheduleBlock from './ProcessingScheduleBlock';
import Checkbox from '../../components/Checkbox';
import { getErrorMessage } from '../../api/client';
import { btnBase, btnLg, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { inputBase, selectBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import type { QueueOrder } from '../../api/types';
import { queueOrderChoices } from '../../utils/queueOrder';
import { DemoDisabled } from '../../components/DemoDisabled';

const STORAGE_KEY = 'settings-section-queue-control';

interface QueueControlSectionProps {
  storageKey?: string;
  processNewEpisodesFirst: boolean;
  onProcessNewEpisodesFirstChange: (enabled: boolean) => void;
  queueManualBoost: number;
  onQueueManualBoostChange: (value: number) => void;
  queueFreshBoost: number;
  onQueueFreshBoostChange: (value: number) => void;
  queueBulkBoost: number;
  onQueueBulkBoostChange: (value: number) => void;
  queueOrder: QueueOrder;
  queueOrderOptions?: readonly QueueOrder[];
  onQueueOrderChange: (value: QueueOrder) => void;
}

function ProviderAdmissionForm({ value }: { value: ProviderBudget }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState({
    enabled: value.enabled,
    maxReservations: value.maxReservations,
    unknownCost: value.unknownCost,
    displayCurrency: value.displayCurrency,
    dailyLimit: value.dailyLimit,
    unknownReserve: value.unknownReserve,
  });
  const [budgetDirty, setBudgetDirty] = useState(false);
  useUnsavedChanges(draft.enabled !== value.enabled || draft.maxReservations !== value.maxReservations
    || draft.unknownCost !== value.unknownCost || draft.displayCurrency !== value.displayCurrency
    || draft.dailyLimit !== value.dailyLimit || draft.unknownReserve !== value.unknownReserve);
  const [preview, setPreview] = useState<{
    currency: string; fromCurrency: string; dailyLimit: string; unknownReserve: string; fromRate: string;
  } | null>(null);
  const [previewApplied, setPreviewApplied] = useState(true);
  const displayedRate = useRef({
    currency: value.displayCurrency,
    localPerUsd: value.fxRate.localPerUsd,
  });
  const [message, setMessage] = useState<string | null>(null);
  const currencies = useQuery({
    queryKey: ['provider-budget-currencies'],
    queryFn: getProviderBudgetCurrencies,
    retry: false,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const rate = useQuery({
    queryKey: ['provider-budget-rate', preview],
    queryFn: () => getProviderBudgetRate(
      preview?.currency as string, preview?.fromCurrency, preview?.dailyLimit, preview?.unknownReserve, preview?.fromRate),
    enabled: preview !== null,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const mutation = useMutation({
    mutationFn: () => updateProviderBudget(budgetDirty ? draft : {
      enabled: draft.enabled,
      dailyLimitMicrousd: value.dailyLimitMicrousd,
      maxReservations: draft.maxReservations,
      unknownCost: draft.unknownCost,
      unknownReserveMicrousd: value.unknownReserveMicrousd,
    }),
    onSuccess: (result) => {
      queryClient.setQueryData(['provider-budget'], result);
      setDraft({
        enabled: result.enabled,
        maxReservations: result.maxReservations,
        unknownCost: result.unknownCost,
        displayCurrency: result.displayCurrency,
        dailyLimit: result.dailyLimit,
        unknownReserve: result.unknownReserve,
      });
      displayedRate.current = { currency: result.displayCurrency, localPerUsd: result.fxRate.localPerUsd };
      setBudgetDirty(false);
      setPreview(null);
      setPreviewApplied(true);
      setMessage('Provider admission settings saved');
    },
    onError: (error) => setMessage(getErrorMessage(error, 'Could not save provider admission settings.')),
  });
  const currentRate = preview?.currency === draft.displayCurrency && previewApplied
    ? rate.data
    : draft.displayCurrency === value.displayCurrency && preview === null ? {
      localPerUsd: value.fxRate.localPerUsd,
      source: value.fxRate.source,
      sourceDate: value.fxRate.sourceDate,
    } : draft.displayCurrency === 'USD' && value.displayCurrency === 'USD' ? {
      localPerUsd: '1', source: 'Identity', sourceDate: null,
    } : undefined;
  useEffect(() => {
    const previous = displayedRate.current;
    if (!rate.data || previous.currency === draft.displayCurrency) return;
    setDraft((current) => ({
      ...current,
      dailyLimit: rate.data.dailyLimit,
      unknownReserve: rate.data.unknownReserve,
    }));
    displayedRate.current = { currency: draft.displayCurrency, localPerUsd: rate.data.localPerUsd };
    setPreviewApplied(true);
  }, [draft.displayCurrency, rate.data]);
  const formatLocal = (microusd: number) => new Intl.NumberFormat(undefined, {
    style: 'currency', currency: draft.displayCurrency,
  }).format((microusd / 1_000_000) * Number(currentRate?.localPerUsd));
  const needsCurrentRate = preview?.currency === draft.displayCurrency && !currentRate;
  const switchPending = preview?.currency === draft.displayCurrency && !previewApplied && !rate.isError;
  const hasSelectedCurrency = currencies.data?.some((currency) => currency.code === draft.displayCurrency);
  const showCurrencyLoadError = currencies.isError || (currencies.isPending && currencies.errorUpdatedAt > 0);

  return <div className="space-y-4">
    <Checkbox checked={draft.enabled} onChange={(enabled) => setDraft({ ...draft, enabled })} label="Enable provider admission controls" />
    <div className="grid gap-4 sm:grid-cols-2">
      <div>
        <label htmlFor="budgetCurrency" className={labelBase}>Budget currency</label>
        <select
          id="budgetCurrency"
          value={draft.displayCurrency}
          disabled={switchPending}
          onChange={(event) => {
            const currency = event.target.value;
            setPreviewApplied(false);
            setPreview({ currency, fromCurrency: draft.displayCurrency, dailyLimit: draft.dailyLimit, unknownReserve: draft.unknownReserve, fromRate: displayedRate.current.localPerUsd });
            setDraft({ ...draft, displayCurrency: currency });
            setBudgetDirty(true);
          }}
          className={`${selectBase} w-full disabled:opacity-50`}
        >
          <option value="USD">USD, US Dollar</option>
          {draft.displayCurrency !== 'USD' && !hasSelectedCurrency && <option value={draft.displayCurrency}>{draft.displayCurrency}</option>}
          {currencies.data?.filter((currency) => currency.code !== 'USD').map((currency) => (
            <option key={currency.code} value={currency.code}>{currency.code}, {currency.name}</option>
          ))}
        </select>
        {showCurrencyLoadError && (
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <p role="alert" className="text-sm text-destructive">
              Could not load currency choices. USD and your saved currency are still available.
            </p>
            <button
              type="button"
              onClick={() => void currencies.refetch()}
              disabled={currencies.isFetching}
              className={`${btnBase} ${btnSecondary}`}
            >
              {currencies.isFetching ? 'Retrying...' : 'Retry'}
            </button>
          </div>
        )}
      </div>
      <div><label htmlFor="dailyBudget" className={labelBase}>Daily limit in {draft.displayCurrency}</label><input id="dailyBudget" value={draft.dailyLimit} inputMode="decimal" disabled={needsCurrentRate} onChange={(event) => { setDraft({ ...draft, dailyLimit: event.target.value }); setBudgetDirty(true); }} className={`${inputBase} w-full`} aria-describedby="dailyBudget-help" /><p id="dailyBudget-help" className="mt-1 text-xs text-muted-foreground">0 allows unlimited daily spending.</p></div>
      <div><label htmlFor="maxReservations" className={labelBase}>Concurrent reservations</label><NumberInput id="maxReservations" value={draft.maxReservations} min={1} max={64} fallback={1} parse={parseInt} onCommit={(maxReservations) => setDraft({ ...draft, maxReservations })} className="w-full" /></div>
      <div><label htmlFor="unknownCost" className={labelBase}>When cost is unknown</label><select id="unknownCost" value={draft.unknownCost} onChange={(event) => setDraft({ ...draft, unknownCost: event.target.value as ProviderBudget['unknownCost'] })} className={`${selectBase} w-full`}><option value="deny">Deny the request</option><option value="reserve">Reserve a fixed amount</option><option value="allow">Allow without a reservation</option></select></div>
    </div>
    {draft.unknownCost === 'reserve' && <div><label htmlFor="unknownReserve" className={labelBase}>Unknown cost reservation in {draft.displayCurrency}</label><input id="unknownReserve" value={draft.unknownReserve} inputMode="decimal" disabled={needsCurrentRate} onChange={(event) => { setDraft({ ...draft, unknownReserve: event.target.value }); setBudgetDirty(true); }} className={`${inputBase} w-full`} /></div>}
    {currentRate && draft.displayCurrency !== 'USD' && <p className="text-xs text-muted-foreground">Rate: 1 USD = {currentRate.localPerUsd} {draft.displayCurrency}, {currentRate.sourceDate ?? 'date unavailable'}, via {currentRate.source}. Saving checks the latest available rate.</p>}
    {rate.isError && <p className="text-sm text-destructive">Could not load a current rate. Choose USD or try again.</p>}
    {currentRate ? <p className="text-xs text-muted-foreground">Today: {formatLocal(value.status.spentMicrousd)} spent, {formatLocal(value.status.reservedMicrousd)} reserved, {value.status.activeReservations} active.</p> : <p className="text-xs text-muted-foreground">Loading the current rate.</p>}
    {message && <p className={`text-sm ${mutation.isError ? 'text-destructive' : 'text-success'}`}>{message}</p>}
    <DemoDisabled>
      <button type="button" onClick={() => mutation.mutate()} disabled={mutation.isPending || needsCurrentRate} className={`${btnLg} ${btnPrimary}`}>{mutation.isPending ? 'Saving...' : 'Save admission settings'}</button>
    </DemoDisabled>
  </div>;
}

interface HoldBlockConfig<
  T extends {
    enabled: boolean; ttlHours?: number;
    llmUsageUrl?: string; rateLimitProbeMinutes?: number;
  }
> {
  queryKey: string[];
  load: () => Promise<T>;
  save: (args: {
    enabled: boolean; ttlHours?: number;
    llmUsageUrl?: string; rateLimitProbeMinutes?: number;
  }) => Promise<unknown>;
  toggleLabel: string;
  ariaLabel: string;
  description: ReactNode;
  /** Omit for a feature with no give-up window. */
  ttlInputId?: string;
  /** Rate-limit-hold only: renders the usage URL + probe interval fields. */
  probeFields?: boolean;
  loadErrorText: string;
  /** Rendered under the toggle while the feature holds the queue. */
  status?: (data: T) => ReactNode | null;
  /** When set, a Reset button appears while status is active (rate-limit-hold). */
  resetAction?: () => Promise<unknown>;
}

// Shared shape of the offline-queue and rate-limit-hold settings: a toggle,
// an optional give-up window, draft state and an explicit Save (#482, #696).
function QueueHoldBlock<
  T extends {
    enabled: boolean; ttlHours?: number;
    llmUsageUrl?: string; rateLimitProbeMinutes?: number;
  }
>(
  { config, active }: { config: HoldBlockConfig<T>; active: boolean }
) {
  const qc = useQueryClient();
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: config.queryKey,
    queryFn: config.load,
    enabled: active,
  });

  const [draft, setDraft] = useState<{
    enabled?: boolean; ttlHours?: number;
    llmUsageUrl?: string; rateLimitProbeMinutes?: number;
  }>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [resetError, setResetError] = useState<string | null>(null);
  const enabled = draft.enabled ?? data?.enabled ?? false;
  const ttlHours = draft.ttlHours ?? data?.ttlHours ?? 48;
  const llmUsageUrl = draft.llmUsageUrl ?? data?.llmUsageUrl ?? '';
  const rateLimitProbeMinutes = draft.rateLimitProbeMinutes ?? data?.rateLimitProbeMinutes ?? 5;
  useUnsavedChanges(!!data && (enabled !== data.enabled
    || (!!config.ttlInputId && ttlHours !== data.ttlHours)
    || (!!config.probeFields && (llmUsageUrl !== data.llmUsageUrl || rateLimitProbeMinutes !== data.rateLimitProbeMinutes))));

  const save = useMutation({
    mutationFn: () => config.save({
      enabled,
      ...(config.ttlInputId ? { ttlHours } : {}),
      ...(config.probeFields ? { llmUsageUrl, rateLimitProbeMinutes } : {}),
    }),
    onSuccess: () => {
      setSaveError(null);
      setDraft({});
      qc.invalidateQueries({ queryKey: config.queryKey });
    },
    onError: (e: unknown) => setSaveError(getErrorMessage(e, 'Could not save settings.')),
  });

  const reset = useMutation({
    mutationFn: () => config.resetAction!(),
    onSuccess: () => {
      setResetError(null);
      qc.invalidateQueries({ queryKey: config.queryKey });
    },
    onError: (e: unknown) => setResetError(getErrorMessage(e, 'Could not reset settings.')),
  });

  if (isLoading || !active) {
    return <SkeletonRows count={3} />;
  }
  if (isError || !data) {
    // A failed GET must not render the editable form from fallback
    // defaults; one Save click would overwrite the real stored settings.
    return (
      <div className="space-y-2">
        <p className="text-sm text-destructive">{config.loadErrorText}</p>
        <button
          type="button"
          onClick={() => refetch()}
          className={`${btnBase} ${btnSecondary}`}
        >
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <label className="flex items-center gap-3 cursor-pointer">
        <ToggleSwitch
          checked={enabled}
          onChange={(v) => setDraft((d) => ({ ...d, enabled: v }))}
          ariaLabel={config.ariaLabel}
        />
        <span className="text-sm font-medium text-foreground">{config.toggleLabel}</span>
      </label>
      <p className="text-sm text-muted-foreground -mt-2">{config.description}</p>

      {config.ttlInputId && (
        <div className="space-y-1">
          <div className="flex items-center gap-3">
            <label
              htmlFor={config.ttlInputId}
              className="text-sm text-muted-foreground whitespace-nowrap"
            >
              Give up after
            </label>
            <NumberInput
              id={config.ttlInputId}
              value={ttlHours}
              min={1}
              max={720}
              step={1}
              fallback={48}
              parse={(s) => parseInt(s, 10)}
              onCommit={(v) => setDraft((d) => ({ ...d, ttlHours: v }))}
              className="w-24"
            />
            <span className="text-xs text-muted-foreground">hours</span>
          </div>
          <p className="text-xs text-muted-foreground">
            Episodes still waiting after this long are marked failed and
            logged. Applies to episodes already in the queue even if you
            turn the toggle off.
          </p>
        </div>
      )}

      {config.probeFields && (
        <div className="space-y-3">
          <div>
            <label htmlFor="llmUsageUrl" className={labelBase}>
              Usage endpoint (optional)
            </label>
            <input
              type="text"
              id="llmUsageUrl"
              value={llmUsageUrl}
              onChange={(e) => setDraft((d) => ({ ...d, llmUsageUrl: e.target.value }))}
              placeholder="https://your-proxy:8001/v1/usage"
              className={`${inputBase} w-full font-mono`}
              aria-describedby="llmUsageUrl-help"
            />
            <p id="llmUsageUrl-help" className="mt-1 text-sm text-muted-foreground">
              Checked first while the queue is paused; without one, a single test
              call to the LLM provider stands in.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <label htmlFor="rateLimitProbeMinutes" className="text-sm text-muted-foreground whitespace-nowrap">
              Check every
            </label>
            <NumberInput
              id="rateLimitProbeMinutes"
              value={rateLimitProbeMinutes}
              min={0}
              max={60}
              step={1}
              fallback={5}
              parse={(s) => parseInt(s, 10)}
              onCommit={(v) => setDraft((d) => ({ ...d, rateLimitProbeMinutes: v }))}
              className="w-24"
            />
            <span className="text-xs text-muted-foreground">minutes</span>
          </div>
          <p className="text-xs text-muted-foreground">
            0 turns off checking; the queue then waits out the provider's own reset.
          </p>
        </div>
      )}

      {(() => {
        const statusNode = config.status?.(data);
        if (!statusNode) return null;
        return (
          <div className="space-y-2">
            <div className="text-sm text-muted-foreground">{statusNode}</div>
            {config.resetAction && (
              <DemoDisabled>
                <button
                  type="button"
                  onClick={() => reset.mutate()}
                  disabled={reset.isPending}
                  className={`${btnBase} ${btnSecondary}`}
                >
                  {reset.isPending ? 'Resetting...' : 'Reset holds now'}
                </button>
              </DemoDisabled>
            )}
            {resetError && <p className="text-sm text-destructive">{resetError}</p>}
          </div>
        );
      })()}

      {saveError && (
        <p className="text-sm text-destructive">{saveError}</p>
      )}

      <div className="flex items-center gap-2">
        <DemoDisabled>
          <button
            type="button"
            onClick={() => save.mutate()}
            disabled={save.isPending}
            className={`${btnLg} ${btnPrimary}`}
          >
            {save.isPending ? 'Saving...' : 'Save'}
          </button>
        </DemoDisabled>
        {save.isSuccess && <SavedBadge className="ml-1" />}
      </div>
    </div>
  );
}

function QueueControlSection({
  storageKey = STORAGE_KEY,
  processNewEpisodesFirst,
  onProcessNewEpisodesFirstChange,
  queueManualBoost,
  onQueueManualBoostChange,
  queueFreshBoost,
  onQueueFreshBoostChange,
  queueBulkBoost,
  onQueueBulkBoostChange,
  queueOrder,
  queueOrderOptions,
  onQueueOrderChange,
}: QueueControlSectionProps) {
  // Both hold blocks read their own endpoint, each of which counts deferred
  // episodes; skip that until the section is on screen.
  const [open, setOpen] = useCollapsibleOpen(storageKey);
  const visible = useSectionVisible(storageKey, open);
  const providerBudget = useQuery({
    queryKey: ['provider-budget'], queryFn: getProviderBudget, enabled: visible,
  });
  return (
    <CollapsibleSection
      title="Queue control"
      subtitle="How episodes move through the processing queue and when they wait."
      storageKey={storageKey}
      onToggle={setOpen}
    >
      <div className="space-y-6">
        <div>
          <h3 className={`${subHeading} mb-1`}>Provider admission</h3>
          <p className="text-sm text-muted-foreground mb-4">Limit concurrent provider requests and reserve a daily allowance before work starts. Final provider charges can exceed an estimate, so this is an admission limit rather than a guaranteed spending cap.</p>
          {providerBudget.data && <ProviderAdmissionForm value={providerBudget.data} />}
        </div>

        {/* Process new episodes first: fresh-episode queue boost, saves immediately */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={processNewEpisodesFirst}
              onChange={onProcessNewEpisodesFirstChange}
              ariaLabel="Process new episodes first"
            />
            <span className="text-sm font-medium text-foreground">
              Process new episodes first
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Episodes published in the last 48 hours jump ahead of queued backlog.
          </p>
        </div>

        {/* Queue priority: how far each kind of request jumps the queue.
            Higher number processes sooner; equal priorities follow the processing order. */}
        <div className="pt-4 border-t border-border">
          <h3 className={`${subHeading} mb-1`}>Queue priority</h3>
          <p className="text-sm text-muted-foreground mb-3">
            How far each request type jumps the queue. Episodes with the same priority follow the Processing order setting.
          </p>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            <div>
              <label htmlFor="queueManualBoost" className={labelBase}>
                Play / Reprocess
              </label>
              <NumberInput
                id="queueManualBoost"
                value={queueManualBoost}
                min={0}
                max={100}
                step={1}
                fallback={20}
                commitOn="blur"
                onCommit={onQueueManualBoostChange} ariaDescribedBy="queueManualBoost-help"
              />
              <p id="queueManualBoost-help" className="mt-2 text-sm text-muted-foreground">
                Playing an unprocessed episode or reprocessing one. Keep highest so your requests skip the backlog. Default 20.
              </p>
            </div>
            <div>
              <label htmlFor="queueFreshBoost" className={labelBase}>
                New episode
              </label>
              <NumberInput
                id="queueFreshBoost"
                value={queueFreshBoost}
                min={0}
                max={100}
                step={1}
                fallback={5}
                commitOn="blur"
                onCommit={onQueueFreshBoostChange} ariaDescribedBy="queueFreshBoost-help"
              />
              <p id="queueFreshBoost-help" className="mt-2 text-sm text-muted-foreground">
                Published in the last 48 hours. Needs the toggle above. Default 5.
              </p>
            </div>
            <div>
              <label htmlFor="queueBulkBoost" className={labelBase}>
                Reprocess all
              </label>
              <NumberInput
                id="queueBulkBoost"
                value={queueBulkBoost}
                min={0}
                max={100}
                step={1}
                fallback={0}
                commitOn="blur"
                onCommit={onQueueBulkBoostChange} ariaDescribedBy="queueBulkBoost-help"
              />
              <p id="queueBulkBoost-help" className="mt-2 text-sm text-muted-foreground">
                Reprocess all and segment re-renders. Leave at 0 to keep backfills last. Default 0.
              </p>
            </div>
          </div>
        </div>

        {/* Processing order: within-feed order for equal-priority episodes, saves immediately */}
        <div className="pt-4 border-t border-border">
          <h3 id="queueOrder-heading" className={`${subHeading} mb-1`}>Processing order</h3>
          <p id="queueOrder-help" className="text-sm text-muted-foreground mb-3">
            Applies within each feed. Priorities still come first.
          </p>
          <DemoDisabled>
            <select
              id="queueOrder"
              value={queueOrder}
              onChange={(e) => onQueueOrderChange(e.target.value as QueueOrder)}
              className={`${selectBase} w-full sm:w-auto`}
              aria-labelledby="queueOrder-heading"
              aria-describedby="queueOrder-help"
            >
              {queueOrderChoices(queueOrderOptions, queueOrder).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </DemoDisabled>
        </div>

        <div className="pt-4 border-t border-border">
          <h3 className={`${subHeading} mb-3`}>Processing schedule</h3>
          <ProcessingScheduleBlock active={visible} />
        </div>

        <div className="pt-4 border-t border-border">
          <QueueHoldBlock
            active={visible}
            config={{
              queryKey: ['offlineQueue'],
              load: getOfflineQueueSettings,
              save: updateOfflineQueueSettings,
              toggleLabel: 'Queue episodes while the LLM or Whisper endpoint is down',
              ariaLabel: 'Offline queue toggle',
              ttlInputId: 'offline-queue-ttl',
              loadErrorText: 'Could not load offline queue settings.',
              description: 'Retry episodes automatically when the endpoint is reachable.',
              status: (data) => {
                const count = Number(data.deferredCount ?? 0);
                return count > 0
                  ? `${count} episode${count === 1 ? '' : 's'} currently waiting for an
                     endpoint to come back.`
                  : null;
              },
            }}
          />
        </div>

        <div className="pt-4 border-t border-border">
          <QueueHoldBlock
            active={visible}
            config={{
              queryKey: ['rateLimitHold'],
              load: getRateLimitHoldSettings,
              save: updateRateLimitHoldSettings,
              resetAction: resetRateLimitHold,
              toggleLabel: 'Pause the queue when the LLM provider is rate limited',
              ariaLabel: 'Rate-limit hold toggle',
              probeFields: true,
              loadErrorText: 'Could not load rate-limit hold settings.',
              description: (
                <>
                  When the provider answers 429 with a reset longer than five
                  minutes, the episode goes back to the queue and nothing else
                  is claimed until the reset passes; shorter resets keep
                  retrying normally. Five rate-limit responses in a row with no
                  reset time pause that provider for 10 minutes, doubling each
                  time up to an hour. Play and Reprocess wait with the rest.
                  Off by default. Turning the toggle off lifts an active pause.
                </>
              ),
              status: (data) => {
                const holdUntil = data.holdUntil ? String(data.holdUntil) : null;
                if (!holdUntil) return null;
                return `Queue paused until ${formatDateTime(holdUntil)} (provider
                  rate limit).`;
              },
            }}
          />
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default QueueControlSection;
