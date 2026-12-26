import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { useMemo, useState } from 'react';
import type {
  LlmProvider,
  ReasoningLevel,
  StageTunables,
  UpdateSettingsPayload,
} from '../../api/types';
import { LLM_PROVIDERS } from '../../api/types';
import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import SavedBadge from './SavedBadge';
import { LlmGate } from './LlmGate';
import DraftNumberInput from '../../components/DraftNumberInput';
import { isSystemOneRoute } from './systemoneWarnings';
import { btnBase, btnLg, btnPrimary, btnGhost } from '../../components/buttonStyles';
import { selectBase, labelBase, underToggle } from '../../components/fieldStyles';
import { subHeading, subCard } from '../../components/pageStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';

// Which per-phase provider override (see llm_route.py) governs a stage block.
// Both chapter blocks route through chaptersProvider.
type ProviderStage = 'detection' | 'verification' | 'review' | 'chapters';

interface StageTunablesSectionProps {
  tunables: StageTunables;
  defaults: Record<keyof StageTunables, number | string | null>;
  llmProvider: LlmProvider;
  // '' (or 'same_as_pass' for reviewProvider) inherits; see AIModelsSection
  // and AdReviewerSection for the matching selectors.
  detectionProvider: string;
  verificationProvider: string;
  chaptersProvider: string;
  reviewProvider: string;
  detectionModel?: string;
  verificationModel?: string;
  chaptersModel?: string;
  reviewModels?: string[];
  reviewRoutes?: { provider: string; model: string }[];
  onSave: (payload: UpdateSettingsPayload) => void;
  saveIsPending: boolean;
  saveIsSuccess: boolean;
  saveError: string | null;
  parallelWindows: number;
  parallelWindowsDefault: number;
  failedWindowRatio: number;
  failedWindowRatioDefault: number;
  omitTemperature: boolean;
  reasoningFallbackLevel: string;
  reasoningFallbackLevelDefault: string;
}

interface StageBlock {
  label: string;
  providerStage: ProviderStage;
  temperatureKey: keyof StageTunables;
  maxTokensKey: keyof StageTunables;
  budgetKey: keyof StageTunables;
  levelKey: keyof StageTunables;
  description: string;
}

const STAGES: StageBlock[] = [
  {
    label: 'Ad detection (pass 1)',
    providerStage: 'detection',
    temperatureKey: 'detectionTemperature',
    maxTokensKey: 'detectionMaxTokens',
    budgetKey: 'detectionReasoningBudget',
    levelKey: 'detectionReasoningLevel',
    description: 'First scan of the full transcript.',
  },
  {
    label: 'Verification (ad detection pass 2)',
    providerStage: 'verification',
    temperatureKey: 'verificationTemperature',
    maxTokensKey: 'verificationMaxTokens',
    budgetKey: 'verificationReasoningBudget',
    levelKey: 'verificationReasoningLevel',
    description: 'Second scan against processed audio.',
  },
  {
    label: 'Reviewer (pass 1 and pass 2)',
    providerStage: 'review',
    temperatureKey: 'reviewerTemperature',
    maxTokensKey: 'reviewerMaxTokens',
    budgetKey: 'reviewerReasoningBudget',
    levelKey: 'reviewerReasoningLevel',
    description: 'Optional confirm/reject pass on detected ads.',
  },
  {
    label: 'Chapter boundary detection',
    providerStage: 'chapters',
    temperatureKey: 'chapterBoundaryTemperature',
    maxTokensKey: 'chapterBoundaryMaxTokens',
    budgetKey: 'chapterBoundaryReasoningBudget',
    levelKey: 'chapterBoundaryReasoningLevel',
    description: 'Finds topic transitions.',
  },
  {
    label: 'Chapter title generation',
    providerStage: 'chapters',
    temperatureKey: 'chapterTitleTemperature',
    maxTokensKey: 'chapterTitleMaxTokens',
    budgetKey: 'chapterTitleReasoningBudget',
    levelKey: 'chapterTitleReasoningLevel',
    description: 'Writes titles for each chapter.',
  },
];

const REASONING_LEVEL_OPTIONS: { value: ReasoningLevel; label: string }[] = [
  { value: 'none', label: 'None' },
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
];

// The 'adDetectionParallelWindows' key is not part of StageTunables (it lives on
// its own settings field) but it is edited in this section's draft.
const PARALLEL_KEY = 'adDetectionParallelWindows';

// Stored as a 0 to 1 fraction, edited as a whole percent.
const FAILED_RATIO_KEY = 'adDetectionMaxFailedWindowRatio';

// 'omitTemperature' is likewise a standalone global setting, edited here
// because it sits right next to the per-stage temperature controls it governs.
const OMIT_TEMPERATURE_KEY = 'omitTemperature';

// Another standalone global setting: the retry level when reasoning uses the whole output budget.
const FALLBACK_KEY = 'reasoningFallbackLevel';
const FALLBACK_OPTIONS = [
  { value: 'auto', label: 'Automatic' },
  { value: 'low', label: 'Low effort first' },
  { value: 'none', label: 'Reasoning off' },
];

type DraftValue = number | string | boolean | null;
type DraftRecord = Record<string, DraftValue>;

const TUNABLE_KEYS: (keyof StageTunables)[] = [
  ...STAGES.flatMap((s) => [s.temperatureKey, s.maxTokensKey, s.budgetKey, s.levelKey]),
  'windowSizeSeconds',
  'windowOverlapSeconds',
];

// Every key this section edits, in a stable order. Used for diffing the draft
// against the server baseline and for building the save payload.
const DRAFT_KEYS: string[] = [...TUNABLE_KEYS, PARALLEL_KEY, FAILED_RATIO_KEY, OMIT_TEMPERATURE_KEY, FALLBACK_KEY];

// Server truth as a flat draft. null means "not set" (resolves to env/default
// at read time); a value means an explicit override.
export function baselineFromTunables<K extends keyof StageTunables>(
  tunables: StageTunables,
  keys: readonly K[],
): { [P in K]: StageTunables[P]['value'] } {
  const b = {} as { [P in K]: StageTunables[P]['value'] };
  for (const k of keys) {
    b[k] = tunables[k]?.value ?? null;
  }
  return b;
}

// Draft state diffed against server truth. Adopts a new baseline via a
// render-phase seed only while the user has no unsaved edits, so a background
// refetch never clobbers an in-progress edit.
export function useServerDraft<K extends string, V>(
  keys: readonly K[],
  serverBaseline: Record<K, V>,
  // A disabled section holds no editable draft, so it must not block navigation.
  active = true,
) {
  const equal = (a: Record<K, V>, b: Record<K, V>) => keys.every((k) => a[k] === b[k]);
  const [draft, setDraft] = useState(serverBaseline);
  const [seenBaseline, setSeenBaseline] = useState(serverBaseline);
  if (serverBaseline !== seenBaseline) {
    if (equal(draft, seenBaseline)) {
      setDraft(serverBaseline);
    }
    setSeenBaseline(serverBaseline);
  }

  const dirty = !equal(draft, serverBaseline);
  useUnsavedChanges(dirty && active);

  const setField = (key: K, value: V) => {
    setDraft((prev) => ({ ...prev, [key]: value }));
  };

  // Only the keys the user changed, so untouched fields are never rewritten.
  // A null value clears the row to default.
  const buildPayload = (): UpdateSettingsPayload => {
    const payload: Partial<Record<K, V>> = {};
    for (const k of keys) {
      if (draft[k] !== serverBaseline[k]) payload[k] = draft[k];
    }
    return payload as UpdateSettingsPayload;
  };

  return { draft, dirty, setField, buildPayload };
}

function buildBaseline(
  tunables: StageTunables,
  parallelWindows: number,
  failedWindowRatio: number,
  omitTemperature: boolean,
  fallbackLevel: string,
): DraftRecord {
  return {
    ...baselineFromTunables(tunables, TUNABLE_KEYS),
    [PARALLEL_KEY]: parallelWindows,
    [FAILED_RATIO_KEY]: failedWindowRatio,
    [OMIT_TEMPERATURE_KEY]: omitTemperature,
    [FALLBACK_KEY]: fallbackLevel,
  };
}

// Empty input -> null (clear to default); otherwise the parsed integer, or null
// on garbage.
export function parseIntField(raw: string): number | null {
  if (raw.trim() === '') return null;
  const v = parseInt(raw, 10);
  return Number.isFinite(v) ? v : null;
}

// Empty input gives null (clear to default); otherwise the parsed number, or null
// on garbage.
export function parseFloatField(raw: string): number | null {
  if (raw.trim() === '') return null;
  const v = parseFloat(raw);
  return Number.isFinite(v) ? v : null;
}

export function readEnvOverride(entry: StageTunables[keyof StageTunables]): string | null {
  return entry?.envOverride ?? null;
}

function ResetButton({
  disabled,
  onClick,
}: {
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title="Reset to default"
      className={`${btnBase} ${btnGhost} ml-2`}
    >
      Reset
    </button>
  );
}

// Standard field row: label + Reset + number input + help text.
export function NumberFieldRow({
  label,
  id,
  labelMuted,
  resetDisabled,
  onReset,
  value,
  fallback,
  min,
  max,
  step,
  placeholder,
  parse,
  onChange,
  disabled,
  help,
}: {
  label: string;
  id?: string;
  labelMuted?: boolean;
  resetDisabled: boolean;
  onReset: () => void;
  value: number | null;
  fallback: number | null;
  min: number;
  max: number;
  step: number;
  placeholder?: string;
  parse: (raw: string) => number | null;
  onChange: (parsed: number | null) => void;
  disabled?: boolean;
  help: string;
}) {
  const inputId = id ?? label.toLowerCase().replace(/[^a-z0-9]+/g, '-');
  return (
    <div>
      <div className="flex items-center justify-between mb-1">
        <label htmlFor={inputId} className={`block text-xs font-medium ${labelMuted ? 'text-muted-foreground' : 'text-foreground'}`}>
          {label}
        </label>
        <ResetButton disabled={resetDisabled} onClick={onReset} />
      </div>
      <DraftNumberInput
        id={inputId}
        value={value}
        fallback={fallback}
        min={min}
        max={max}
        step={step}
        placeholder={placeholder}
        parse={parse}
        onChange={onChange}
        disabled={disabled}
        ariaDescribedBy={inputId + '-help'}
      />
      <p id={inputId + '-help'} className="mt-1 text-xs text-muted-foreground">{help}</p>
    </div>
  );
}

function StageBlockEditor({
  block,
  tunables,
  defaults,
  draft,
  stageProvider,
  chatControlsDisabled,
  omitTemperature,
  setField,
}: {
  block: StageBlock;
  tunables: StageTunables;
  defaults: Record<keyof StageTunables, number | string | null>;
  draft: DraftRecord;
  stageProvider: LlmProvider;
  chatControlsDisabled: boolean;
  omitTemperature: boolean;
  setField: (key: string, value: DraftValue) => void;
}) {
  const tempEnv = readEnvOverride(tunables[block.temperatureKey]);
  const maxEnv = readEnvOverride(tunables[block.maxTokensKey]);
  const budgetEnv = readEnvOverride(tunables[block.budgetKey]);
  const levelEnv = readEnvOverride(tunables[block.levelKey]);

  const useAnthropic = stageProvider === LLM_PROVIDERS.ANTHROPIC;
  const tempNotSent = omitTemperature || useAnthropic;
  let tempHelp = '0.0 = deterministic. Higher = more variation.';
  if (omitTemperature) tempHelp = 'Not sent: "Do not send temperature" is on.';
  else if (useAnthropic) tempHelp = 'Not sent: the Anthropic API does not accept temperature.';
  else if (tempEnv) tempHelp = `Default from ${tempEnv}.`;

  const tempDraft = draft[block.temperatureKey] as number | null;
  const maxDraft = draft[block.maxTokensKey] as number | null;
  const budgetDraft = draft[block.budgetKey] as number | null;
  const levelDraft = draft[block.levelKey] as ReasoningLevel | null;

  return (
    <div className={`${subCard} p-3 space-y-3`}>
      <div>
        <h4 className={subHeading}>{block.label}</h4>
        <p className="text-xs text-muted-foreground mt-0.5">{block.description}</p>
        {chatControlsDisabled && <p className="mt-1 text-xs text-warning">Chat settings do not apply to System One.</p>}
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <NumberFieldRow
          label="Temperature"
          id={String(block.temperatureKey)}
          labelMuted={tempNotSent}
          resetDisabled={tempDraft === null || tempNotSent}
          onReset={() => setField(block.temperatureKey, null)}
          value={tempDraft}
          fallback={defaults[block.temperatureKey] as number | null}
          min={0}
          max={2}
          step={0.1}
          parse={parseFloatField}
          onChange={(parsed) => setField(block.temperatureKey, parsed)}
          disabled={tempNotSent || chatControlsDisabled}
          help={tempHelp}
        />

        <NumberFieldRow
          label="Max tokens"
          id={String(block.maxTokensKey)}
          resetDisabled={maxDraft === null}
          onReset={() => setField(block.maxTokensKey, null)}
          value={maxDraft}
          fallback={defaults[block.maxTokensKey] as number | null}
          min={128}
          max={32768}
          step={128}
          parse={parseIntField}
          onChange={(parsed) => setField(block.maxTokensKey, parsed)}
          disabled={chatControlsDisabled}
          help={maxEnv ? `Default from ${maxEnv}.` : 'Response cap. Too low cuts off mid-JSON.'}
        />
      </div>

      {useAnthropic && (
        <NumberFieldRow
          label="Reasoning budget (legacy Anthropic models)"
          id={String(block.budgetKey)}
          resetDisabled={budgetDraft === null || chatControlsDisabled}
          onReset={() => setField(block.budgetKey, null)}
          value={budgetDraft}
          fallback={null}
          min={1024}
          max={65536}
          step={512}
          placeholder="Leave blank for the model default"
          parse={parseIntField}
          onChange={(parsed) => setField(block.budgetKey, parsed)}
          disabled={chatControlsDisabled}
          help={
            budgetEnv
              ? `Default from ${budgetEnv}.`
              : 'Manual thinking budget (1024-65536 tokens). Adaptive-only models use the effort setting below.'
          }
        />
      )}
      <div>
        <div className="flex items-center justify-between mb-1">
          <label htmlFor={String(block.levelKey)} className={labelBase}>
            {useAnthropic ? 'Reasoning effort (adaptive Anthropic models)' : 'Reasoning effort'}
          </label>
          <ResetButton
            disabled={levelDraft === null || chatControlsDisabled}
            onClick={() => setField(block.levelKey, null)}
          />
        </div>
        <select
          id={String(block.levelKey)}
          value={levelDraft ?? ''}
          onChange={(e) => {
            const v = e.target.value;
            setField(block.levelKey, v === '' ? null : (v as ReasoningLevel));
          }}
          className={`w-full min-h-11 sm:min-h-0 ${selectBase}`}
          disabled={chatControlsDisabled}
          aria-describedby={String(block.levelKey) + '-help'}
        >
          <option value="">Default (provider decides)</option>
          {REASONING_LEVEL_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>{opt.label}</option>
          ))}
        </select>
        <p id={String(block.levelKey) + '-help'} className="mt-1 text-xs text-muted-foreground">
          {levelEnv
            ? `Default from ${levelEnv}.`
            : useAnthropic
              ? 'Blank uses the provider default. None disables thinking where allowed, otherwise low. Legacy models use the budget above.'
              : 'How hard the model thinks. Higher = slower but better.'}
        </p>
      </div>
    </div>
  );
}

function WindowConfigBlock({
  tunables,
  defaults,
  draft,
  crossFieldError,
  setField,
}: {
  tunables: StageTunables;
  defaults: Record<keyof StageTunables, number | string | null>;
  draft: DraftRecord;
  crossFieldError: string | null;
  setField: (key: string, value: DraftValue) => void;
}) {
  const sizeEnv = readEnvOverride(tunables.windowSizeSeconds);
  const overlapEnv = readEnvOverride(tunables.windowOverlapSeconds);

  const sizeDraft = draft.windowSizeSeconds as number | null;
  const overlapDraft = draft.windowOverlapSeconds as number | null;

  return (
    <div className={`${subCard} p-3 space-y-3`}>
      <div>
        <h4 className={subHeading}>Detection window</h4>
        <p className="text-xs text-muted-foreground mt-0.5">
          Transcript chunk size for ad detection. Shrink for small-context local LLMs. Also sizes System One windows.
        </p>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <NumberFieldRow
          label="Window size (seconds)"
          id="windowSizeSeconds"
          resetDisabled={sizeDraft === null}
          onReset={() => setField('windowSizeSeconds', null)}
          value={sizeDraft}
          fallback={defaults.windowSizeSeconds as number | null}
          min={120}
          max={10800}
          step={30}
          parse={parseIntField}
          onChange={(parsed) => setField('windowSizeSeconds', parsed)}
          help={
            sizeEnv
              ? `Default from ${sizeEnv}.`
              : '120 to 10800. Default 600 (10 min). Larger windows put more transcript in each call, easing request-rate limits on free tiers.'
          }
        />

        <NumberFieldRow
          label="Overlap (seconds)"
          id="windowOverlapSeconds"
          resetDisabled={overlapDraft === null}
          onReset={() => setField('windowOverlapSeconds', null)}
          value={overlapDraft}
          fallback={defaults.windowOverlapSeconds as number | null}
          min={0}
          max={1770}
          step={30}
          parse={parseIntField}
          onChange={(parsed) => setField('windowOverlapSeconds', parsed)}
          help={
            overlapEnv
              ? `Default from ${overlapEnv}.`
              : 'Must be less than window size. Default 180 (3 min).'
          }
        />
      </div>

      {crossFieldError && (
        <p className="text-xs text-destructive">{crossFieldError}</p>
      )}
    </div>
  );
}

function ConcurrencyConfigBlock({
  value,
  defaultValue,
  failedRatio,
  failedRatioDefault,
  setField,
}: {
  value: number;
  defaultValue: number;
  failedRatio: number;
  failedRatioDefault: number;
  setField: (key: string, value: DraftValue) => void;
}) {
  return (
    <div className={`${subCard} p-3 space-y-3`}>
      <div>
        <h4 className={subHeading}>Detection concurrency</h4>
        <p className="text-xs text-muted-foreground mt-0.5">
          Transcript windows sent to the LLM at once. 1 is sequential. Higher cuts detection time but raises load on your provider.
        </p>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <NumberFieldRow
          label="Parallel ad-detection windows"
          id="adDetectionParallelWindows"
          resetDisabled={value === defaultValue}
          onReset={() => setField(PARALLEL_KEY, defaultValue)}
          value={value}
          fallback={defaultValue}
          min={1}
          max={32}
          step={1}
          parse={(raw) => {
            if (raw.trim() === '') return defaultValue;
            const v = parseInt(raw, 10);
            if (!Number.isFinite(v)) return null;
            return Math.max(1, Math.min(32, v));
          }}
          onChange={(parsed) => {
            if (parsed === null) return;
            setField(PARALLEL_KEY, parsed);
          }}
          help={`1 to 32. Default ${defaultValue}.`}
        />
        <NumberFieldRow
          label="Failed window limit"
          id={FAILED_RATIO_KEY}
          resetDisabled={failedRatio === failedRatioDefault}
          onReset={() => setField(FAILED_RATIO_KEY, failedRatioDefault)}
          value={Math.round(failedRatio * 100)}
          fallback={Math.round(failedRatioDefault * 100)}
          min={0}
          max={100}
          step={1}
          parse={(raw) => {
            if (raw.trim() === '') return Math.round(failedRatioDefault * 100);
            const v = parseInt(raw, 10);
            if (!Number.isFinite(v)) return null;
            return Math.max(0, Math.min(100, v));
          }}
          onChange={(parsed) => {
            if (parsed === null) return;
            setField(FAILED_RATIO_KEY, parsed / 100);
          }}
          help={`0 to 100 percent. Default ${Math.round(failedRatioDefault * 100)}. A detection pass fails when more than this share of its windows fail.`}
        />
      </div>
    </div>
  );
}

function FallbackLevelBlock({
  value,
  defaultValue,
  setField,
}: {
  value: string;
  defaultValue: string;
  setField: (key: string, value: DraftValue) => void;
}) {
  const defaultLabel = FALLBACK_OPTIONS.find((o) => o.value === defaultValue)?.label ?? defaultValue;
  return (
    <div className={`${subCard} p-3 space-y-1`}>
      <div className="flex items-center justify-between">
        <label htmlFor={FALLBACK_KEY} className="block text-xs font-medium text-foreground">Reasoning fallback level</label>
        <ResetButton disabled={value === defaultValue} onClick={() => setField(FALLBACK_KEY, defaultValue)} />
      </div>
      <select
        id={FALLBACK_KEY}
        value={value}
        onChange={(e) => setField(FALLBACK_KEY, e.target.value)}
        aria-describedby={`${FALLBACK_KEY}-help`}
        className={`w-full min-h-11 sm:min-h-0 ${selectBase}`}
      >
        {FALLBACK_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
      <p id={`${FALLBACK_KEY}-help`} className="text-xs text-muted-foreground">
        When a model uses its whole output budget on reasoning, the retry runs with less reasoning. Automatic turns
        reasoning off for the Ollama provider and tries low effort first elsewhere; pick Low effort first or Reasoning
        off to force one. Default: {defaultLabel}.
      </p>
    </div>
  );
}

function OmitTemperatureToggle({
  checked,
  onChange,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <div className={`${subCard} p-3`}>
      <label className="flex items-center gap-3 cursor-pointer">
        <ToggleSwitch
          checked={checked}
          onChange={onChange}
          ariaLabel="Do not send temperature"
        />
        <span className="text-sm font-medium text-foreground">
          Do not send temperature
        </span>
      </label>
      <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
        Omits temperature from every LLM call, for models that reject it. Anthropic never receives it.
      </p>
    </div>
  );
}

function StageTunablesSection({
  tunables,
  defaults,
  llmProvider,
  detectionProvider,
  verificationProvider,
  chaptersProvider,
  reviewProvider,
  detectionModel = '',
  verificationModel = '',
  chaptersModel = '',
  reviewModels = [],
  reviewRoutes,
  onSave,
  saveIsPending,
  saveIsSuccess,
  saveError,
  parallelWindows,
  parallelWindowsDefault,
  failedWindowRatio,
  failedWindowRatioDefault,
  omitTemperature,
  reasoningFallbackLevel,
  reasoningFallbackLevelDefault,
}: StageTunablesSectionProps) {
  const llmEnabled = useLlmEnabled();
  const serverBaseline = useMemo(
    () => buildBaseline(tunables, parallelWindows, failedWindowRatio, omitTemperature, reasoningFallbackLevel),
    [tunables, parallelWindows, failedWindowRatio, omitTemperature, reasoningFallbackLevel],
  );
  const { draft, dirty, setField, buildPayload } = useServerDraft(DRAFT_KEYS, serverBaseline, llmEnabled);

  const sizeEff = (draft.windowSizeSeconds ?? defaults.windowSizeSeconds) as number | null;
  const overlapEff = (draft.windowOverlapSeconds ?? defaults.windowOverlapSeconds) as number | null;
  const crossFieldError =
    sizeEff !== null && overlapEff !== null && overlapEff >= sizeEff
      ? 'Overlap must be less than window size.'
      : null;
  const omitTemperatureDraft = draft[OMIT_TEMPERATURE_KEY] as boolean;

  // Mixed inherited review routes retain controls for their chat pass.
  const effectiveDetectionProvider = (detectionProvider || llmProvider) as LlmProvider;
  const effectiveVerificationProvider = (verificationProvider || effectiveDetectionProvider) as LlmProvider;
  const effectiveChaptersProvider = (chaptersProvider || effectiveDetectionProvider) as LlmProvider;
  const fallbackReviewProvider = (
    reviewProvider && reviewProvider !== 'same_as_pass' ? reviewProvider : effectiveDetectionProvider
  ) as LlmProvider;
  const effectiveReviewRoutes = reviewRoutes ?? [
    { provider: fallbackReviewProvider, model: reviewModels[0] ?? detectionModel },
    { provider: reviewProvider && reviewProvider !== 'same_as_pass' ? reviewProvider : effectiveVerificationProvider,
      model: reviewModels[1] ?? verificationModel },
  ];
  const reviewIsNative = effectiveReviewRoutes.map(({ provider, model }) => isSystemOneRoute(provider, model));
  const effectiveReviewProvider = (effectiveReviewRoutes.find((route) => !isSystemOneRoute(route.provider, route.model))?.provider
    ?? fallbackReviewProvider) as LlmProvider;
  const providerByStage: Record<ProviderStage, LlmProvider> = {
    detection: effectiveDetectionProvider,
    verification: effectiveVerificationProvider,
    review: effectiveReviewProvider,
    chapters: effectiveChaptersProvider,
  };
  const modelsByStage: Record<ProviderStage, string[]> = {
    detection: [detectionModel],
    verification: [verificationModel],
    chapters: [chaptersModel],
    review: reviewModels.length ? reviewModels : [detectionModel],
  };

  return (
    <CollapsibleSection title="LLM tunables">
      <p className="text-sm text-muted-foreground mb-3">
        Temperature, max tokens, reasoning, detection-window geometry, and parallelism. Applies on the next episode.
      </p>
      <LlmGate disabled={!llmEnabled} id="stage-tunables" className="space-y-3">
        <OmitTemperatureToggle
          checked={omitTemperatureDraft}
          onChange={(checked) => setField(OMIT_TEMPERATURE_KEY, checked)}
        />
        {STAGES.map((block) => (
          <StageBlockEditor
            key={block.label}
            block={block}
            tunables={tunables}
            defaults={defaults}
            draft={draft}
            stageProvider={providerByStage[block.providerStage]}
            chatControlsDisabled={block.providerStage === 'review'
              ? reviewIsNative.every(Boolean)
              : modelsByStage[block.providerStage].some((model) =>
                isSystemOneRoute(providerByStage[block.providerStage], model))}
            omitTemperature={omitTemperatureDraft}
            setField={setField}
          />
        ))}
        <FallbackLevelBlock
          value={draft[FALLBACK_KEY] as string}
          defaultValue={reasoningFallbackLevelDefault}
          setField={setField}
        />
        <WindowConfigBlock
          tunables={tunables}
          defaults={defaults}
          draft={draft}
          crossFieldError={crossFieldError}
          setField={setField}
        />
        <ConcurrencyConfigBlock
          value={draft[PARALLEL_KEY] as number}
          defaultValue={parallelWindowsDefault}
          failedRatio={draft[FAILED_RATIO_KEY] as number}
          failedRatioDefault={failedWindowRatioDefault}
          setField={setField}
        />

        <div className="pt-2 flex items-center">
          <DemoDisabled>
            <button
              type="button"
              onClick={() => onSave(buildPayload())}
              disabled={!dirty || saveIsPending || !!crossFieldError}
              className={`${btnLg} ${btnPrimary}`}
            >
              {saveIsPending ? 'Saving...' : 'Save LLM tunables'}
            </button>
          </DemoDisabled>
          {saveIsSuccess && !dirty && !saveError && <SavedBadge className="ml-3" />}
          {saveError && (
            <span className="ml-3 text-sm text-destructive">{saveError}</span>
          )}
        </div>
      </LlmGate>
    </CollapsibleSection>
  );
}

export default StageTunablesSection;
