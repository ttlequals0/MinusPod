import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { formatDateTime } from '../../utils/format';
import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';
import CollapsibleSection, { useCollapsibleOpen, useSectionVisible } from '../../components/CollapsibleSection';
import { SkeletonRows } from '../../components/Skeleton';
import ToggleSwitch from '../../components/ToggleSwitch';
import NumberInput from '../../components/NumberInput';
import { ConfirmModal } from '../../components/Modal';
import { ApiError, getErrorMessage } from '../../api/client';
import {
  getPatternCleanupStatus,
  patternCleanupQueryKey,
  runPatternCleanup,
  updatePatternCleanupSettings,
  type PatternCleanupSettings,
} from '../../api/patternCleanup';
import { SAME_AS_DETECTION, SLOT_PRIMARY, SLOT_SECONDARY, type ProviderSlot } from '../../api/types';
import { useModelCatalog } from '../../hooks/useModelCatalog';
import SavedBadge from './SavedBadge';
import CronScheduleField from './CronScheduleField';
import ModelSelect from './ModelSelect';
import StageProviderSelect, { inheritedSlotOptions } from './StageProviderSelect';
import { isSystemOneRoute } from './systemoneWarnings';
import { btnBase, btnLg, btnPrimary, btnSecondary } from '../../components/buttonStyles';
import { focusRing, labelBase, underToggle } from '../../components/fieldStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { LLM_DISABLED_REASON, LlmGate, isLlmDisabledError } from './LlmGate';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';

interface PatternCleanupSectionProps {
  // Provider types behind each slot; secondaryProvider is '' when that slot is unusable.
  primaryProvider: string;
  secondaryProvider: string;
  secondaryEnabled: boolean;
  detectionSlot: ProviderSlot;
  primaryBaseUrl?: string;
  secondaryBaseUrl?: string;
  detectionModel?: string;
  providerIdentityHasUnsavedChanges?: boolean;
}

const STORAGE_KEY = 'settings-section-pattern-cleanup';

function runErrorMessage(e: unknown): string {
  if (isLlmDisabledError(e)) return LLM_DISABLED_REASON;
  if (e instanceof ApiError && e.status === 409) return 'A cleanup run is already in progress.';
  return getErrorMessage(e, 'Could not start the cleanup run');
}

function PatternCleanupSection({
  primaryProvider, secondaryProvider, secondaryEnabled, detectionSlot,
  primaryBaseUrl = '', secondaryBaseUrl = '',
  detectionModel = '',
  providerIdentityHasUnsavedChanges = false,
}: PatternCleanupSectionProps) {
  const llmEnabled = useLlmEnabled();
  const qc = useQueryClient();
  // Fetch only while the card is on screen; the card is collapsed by default.
  const [open, setOpen] = useCollapsibleOpen(STORAGE_KEY);
  const visible = useSectionVisible(STORAGE_KEY, open);
  const { data, isError, refetch } = useQuery({
    queryKey: patternCleanupQueryKey,
    queryFn: getPatternCleanupStatus,
    enabled: visible,
    // Poll while a run is going so the last-run line updates when it ends.
    refetchInterval: (query) => (query.state.data?.inProgress ? 3_000 : false),
  });

  const [draft, setDraft] = useState<Partial<PatternCleanupSettings>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [confirmForce, setConfirmForce] = useState(false);
  const modelSelection = draft.model ?? (
    data?.modelMissing ? '' : data?.model || SAME_AS_DETECTION
  );

  const settings: PatternCleanupSettings = {
    enabled: draft.enabled ?? data?.enabled ?? false,
    cron: draft.cron ?? data?.cron ?? '0 4 * * 0',
    batchSize: draft.batchSize ?? data?.batchSize ?? 25,
    unusedDays: draft.unusedDays ?? data?.unusedDays ?? 90,
    autoApplyNew: draft.autoApplyNew ?? data?.autoApplyNew ?? false,
    provider: draft.provider ?? (data?.provider || SAME_AS_DETECTION),
    model: modelSelection === SAME_AS_DETECTION ? '' : modelSelection,
  };
  const cleanupSlot = settings.provider === SLOT_SECONDARY
    ? (secondaryProvider ? SLOT_SECONDARY : SLOT_PRIMARY)
    : settings.provider === SLOT_PRIMARY ? SLOT_PRIMARY : detectionSlot;
  const accountIdentity = (slot: ProviderSlot, provider: string, baseUrl: string) =>
    `${slot}:${provider}:${provider === 'ollama' || provider === 'openai-compatible' ? baseUrl.trim() : ''}`;
  const identityForSlot = (slot: ProviderSlot) => slot === SLOT_SECONDARY
    ? accountIdentity(slot, secondaryProvider, secondaryBaseUrl)
    : accountIdentity(slot, primaryProvider, primaryBaseUrl);
  const cleanupIdentity = identityForSlot(cleanupSlot);
  const cleanupProvider = cleanupSlot === SLOT_SECONDARY ? secondaryProvider : primaryProvider;
  const cleanupModel = modelSelection === SAME_AS_DETECTION ? detectionModel : modelSelection || detectionModel;
  const cleanupUsesSystemOne = isSystemOneRoute(cleanupProvider, cleanupModel);
  const previousCleanupIdentity = useRef<string | null>(null);
  const hasUnsavedChanges = !!data && (
    settings.enabled !== data.enabled
    || settings.cron !== data.cron
    || settings.batchSize !== data.batchSize
    || settings.unusedDays !== data.unusedDays
    || settings.autoApplyNew !== data.autoApplyNew
    || settings.provider !== (data.provider || SAME_AS_DETECTION)
    || modelSelection !== (data.modelMissing ? '' : data.model || SAME_AS_DETECTION)
  );
  const autoApplyDim = settings.enabled ? '' : 'opacity-50';
  const autoApplyLocked = !settings.enabled || (cleanupUsesSystemOne && !settings.autoApplyNew);
  const update = (patch: Partial<PatternCleanupSettings>) => setDraft((d) => ({ ...d, ...patch }));
  useUnsavedChanges(hasUnsavedChanges && llmEnabled);

  useEffect(() => {
    if (!data) return;
    if (providerIdentityHasUnsavedChanges
        && previousCleanupIdentity.current !== null
        && previousCleanupIdentity.current !== cleanupIdentity
        && settings.model !== '') update({ model: '' });
    previousCleanupIdentity.current = cleanupIdentity;
  }, [cleanupIdentity, data, providerIdentityHasUnsavedChanges, settings.model]);

  const changeProvider = (provider: string) => {
    const nextSlot = provider === SLOT_SECONDARY
      ? (secondaryProvider ? SLOT_SECONDARY : SLOT_PRIMARY)
      : provider === SLOT_PRIMARY ? SLOT_PRIMARY : detectionSlot;
    update({
      provider,
      ...(identityForSlot(nextSlot) !== cleanupIdentity && settings.model !== '' ? { model: '' } : {}),
    });
  };

  // Mirrors llm_route: an unusable secondary falls back to the primary.
  const slot = cleanupSlot;
  const catalog = useModelCatalog(
    slot === SLOT_SECONDARY ? secondaryProvider : primaryProvider, slot, visible && !!data && llmEnabled,
  );

  const save = useMutation({
    mutationFn: () => updatePatternCleanupSettings(settings),
    onSuccess: () => {
      setSaveError(null);
      setDraft({});
      qc.invalidateQueries({ queryKey: patternCleanupQueryKey });
      qc.invalidateQueries({ queryKey: ['settings'] });
    },
    onError: (e: unknown) => setSaveError(getErrorMessage(e, 'Could not save settings.')),
  });

  const run = useMutation({
    mutationFn: (force: boolean) => runPatternCleanup(force),
    onError: (e: unknown) => {
      if (isLlmDisabledError(e)) qc.invalidateQueries({ queryKey: ['settings'] });
    },
    onSettled: () => {
      setConfirmForce(false);
      qc.invalidateQueries({ queryKey: patternCleanupQueryKey });
    },
  });

  const running = run.isPending || !!data?.inProgress;
  const runDisabled = running || save.isPending || hasUnsavedChanges || !!data?.modelMissing || cleanupUsesSystemOne;
  const summary = data?.lastSummary;
  const waiting = data ? data.pending.total + (data.sponsorPending?.total ?? 0) : 0;

  return (
    <CollapsibleSection
      title="Pattern cleanup"
      subtitle="Reviews learned patterns with an LLM and suggests trims, splits, renames and retirements for you to approve. New patterns can be trimmed or split automatically. Off by default."
      storageKey={STORAGE_KEY}
      anchorId="pattern-cleanup-section"
      onToggle={setOpen}
    >
      {isError ? (
        <div className="space-y-2">
          <p className="text-sm text-destructive">Could not load pattern cleanup settings.</p>
          <button type="button" onClick={() => refetch()} className={`${btnBase} ${btnSecondary}`}>
            Retry
          </button>
        </div>
      ) : !data ? (
        <SkeletonRows count={3} />
      ) : (
        <LlmGate disabled={!llmEnabled} id="pattern-cleanup" className="space-y-4">
        {cleanupUsesSystemOne && (
          <div role="status" className="rounded-lg border border-warning/30 bg-warning/10 p-3 text-sm text-warning">
            System One does not support pattern cleanup. Disable cleanup or select a chat provider and model.
          </div>
        )}
          <div>
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={settings.enabled}
                onChange={(v) => update({ enabled: v })}
                disabled={!settings.enabled && cleanupUsesSystemOne}
                ariaLabel="Enable scheduled pattern cleanup"
              />
              <span className="text-sm font-medium text-foreground">Enable scheduled cleanup</span>
            </label>
            <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
              Only learned patterns are reviewed; AdSieve and manual patterns are left alone.
              Suggestions wait on the Patterns page until you approve or reject them, and an
              approved change can be undone.
              {!cleanupUsesSystemOne && <> Run now works with scheduling off.</>}
            </p>
          </div>

          <div className={underToggle}>
            <label className={`flex items-center gap-3 ${autoApplyLocked ? 'cursor-not-allowed' : 'cursor-pointer'}`}>
              <ToggleSwitch
                checked={settings.autoApplyNew}
                onChange={(v) => update({ autoApplyNew: v })}
                disabled={autoApplyLocked}
                ariaLabel="Fix new patterns automatically"
              />
              <span className={`text-sm font-medium text-foreground ${autoApplyDim}`}>
                Fix new patterns automatically
              </span>
            </label>
            <p className={`${underToggle} mt-2 text-sm text-muted-foreground ${autoApplyDim}`}>
              Patterns learned while an episode is processed are checked in the background
              afterwards. A trim or split is applied without asking and can be undone on the
              Cleanup tab. It never delays an episode. Works only while scheduled cleanup is on.
            </p>
          </div>

          {settings.enabled && (
            <div className="max-sm:[&_input]:min-h-11 max-sm:[&_select]:min-h-11 max-sm:[&_button]:min-h-11">
              <CronScheduleField
                id="pattern-cleanup-cron"
                value={settings.cron}
                onChange={(v) => update({ cron: v })}
                placeholder="0 4 * * 0"
              />
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 max-sm:[&_select]:min-h-11 max-sm:[&_input]:min-h-11 max-sm:[&_button]:min-h-11 max-sm:[&_label]:min-h-11 [&_label]:flex [&_label]:items-center">
            <StageProviderSelect
              id="patternCleanupProvider"
              label="Cleanup provider"
              value={settings.provider}
              options={inheritedSlotOptions(secondaryEnabled)}
              onChange={changeProvider}
              secondaryEnabled={secondaryEnabled}
            />
            <ModelSelect
              id="patternCleanupModel"
              label="Cleanup model"
              value={modelSelection}
              catalog={catalog}
              onChange={(v) => update({ model: v })}
              inheritLabel="Same as detection model"
              inheritValue={SAME_AS_DETECTION}
              description="A higher quality model gives better trims and splits"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label htmlFor="pattern-cleanup-batch" className={labelBase}>
                Patterns per run
              </label>
              <NumberInput
                id="pattern-cleanup-batch"
                min={1}
                max={200}
                step={1}
                fallback={25}
                parse={(s) => parseInt(s, 10)}
                value={settings.batchSize}
                onCommit={(n) => update({ batchSize: n })}
                className="w-24"
                ariaDescribedBy="pattern-cleanup-batch-help"
              />
              <p id="pattern-cleanup-batch-help" className="text-xs text-muted-foreground">
                Patterns not yet reviewed go first. 1 to 200.
              </p>
            </div>
            <div className="space-y-1">
              <label htmlFor="pattern-cleanup-unused" className={labelBase}>
                Retire after (days unused)
              </label>
              <NumberInput
                id="pattern-cleanup-unused"
                min={7}
                max={3650}
                step={1}
                fallback={90}
                parse={(s) => parseInt(s, 10)}
                value={settings.unusedDays}
                onCommit={(n) => update({ unusedDays: n })}
                className="w-24"
                ariaDescribedBy="pattern-cleanup-unused-help"
              />
              <p id="pattern-cleanup-unused-help" className="text-xs text-muted-foreground">
                Suggests retiring a pattern with no matches for this long. 7 to 3650.
              </p>
            </div>
          </div>

          {saveError && <p className="text-sm text-destructive">{saveError}</p>}
          {hasUnsavedChanges && (
            <p className="text-sm text-muted-foreground">Save changes before starting a run.</p>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <DemoDisabled>
              <button
                type="button"
                onClick={() => save.mutate()}
                disabled={save.isPending || modelSelection === '' || (settings.enabled && cleanupUsesSystemOne)}
                className={`${btnLg} ${btnPrimary}`}
              >
                {save.isPending ? 'Saving...' : 'Save'}
              </button>
            </DemoDisabled>
            <button
              type="button"
              onClick={() => run.mutate(false)}
              disabled={runDisabled}
              className={`${btnBase} ${btnSecondary}`}
            >
              {running ? 'Running...' : 'Run now'}
            </button>
            <button
              type="button"
              onClick={() => setConfirmForce(true)}
              disabled={runDisabled}
              className={`${btnBase} ${btnSecondary}`}
            >
              Force recheck all
            </button>
            {save.isSuccess && <SavedBadge className="ml-1" />}
            {run.isError && (
              <span className={`text-sm ${isLlmDisabledError(run.error) ? 'text-muted-foreground' : 'text-destructive'}`}>
                {runErrorMessage(run.error)}
              </span>
            )}
          </div>

          <div className="text-sm text-muted-foreground pt-2 border-t border-border space-y-0.5">
            {data.inProgress && data.lastRun && (
              <div>
                <span className="font-medium text-foreground">Running since:</span>{' '}
                {formatDateTime(data.lastRun)}
              </div>
            )}
            <div>
              <span className="font-medium text-foreground">Last run:</span>{' '}
              {formatDateTime(summary?.finishedAt ?? null)}
              {summary && (
                <>
                  {': '}
                  {summary.reviewedCount} reviewed, {summary.suggestedCount} suggested, {summary.skippedCount} skipped
                  {summary.errorCount > 0 && `, ${summary.errorCount} failed`}
                </>
              )}
            </div>
            {waiting > 0 && (
              <div>
                <span className="font-medium text-foreground">Waiting for review:</span>{' '}
                <Link to="/patterns?tab=cleanup" className={`text-primary hover:underline ${focusRing}`}>
                  {waiting} {waiting === 1 ? 'suggestion' : 'suggestions'}
                </Link>
              </div>
            )}
            {data.lastError && !data.inProgress && (
              <div className="text-destructive">
                <span className="font-medium">Last error:</span> {data.lastError}
              </div>
            )}
          </div>
        </LlmGate>
      )}

      {confirmForce && (
        <ConfirmModal
          title="Recheck active learned patterns?"
          confirmLabel="Recheck patterns"
          busyLabel="Starting..."
          destructive={false}
          pending={run.isPending}
          onCancel={() => setConfirmForce(false)}
          onConfirm={() => run.mutate(true)}
        >
          <p>
            Every active learned pattern will be reviewed again, including ones you already
            approved or rejected. Pending suggestions will be replaced. Later manual or scheduled
            runs continue through the remaining patterns. Clicking Force recheck all again restarts
            this process. Each run sends up to {settings.batchSize} patterns to the LLM.
          </p>
        </ConfirmModal>
      )}
    </CollapsibleSection>
  );
}

export default PatternCleanupSection;
