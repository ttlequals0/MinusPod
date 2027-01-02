import { useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { getNetworks, getPlatforms, updateFeed, UpdateFeedPayload, CUE_SCORE_MIN, CUE_SCORE_MAX, rerenderSegments, RerenderSegmentsResult } from '../../api/feeds';
import { listCueTemplates } from '../../api/cueTemplates';
import { getSettings, getAudioSettings } from '../../api/settings';
import { AUDIOBOOKSHELF_QUERY_KEY, getAudiobookshelfSettings } from '../../api/audiobookshelf';
import { getErrorMessage } from '../../api/client';
import { queueOrderChoices, queueOrderLabel } from '../../utils/queueOrder';
import { isOneOffsFeed, type Feed, type LowAdYieldAction, type EpisodeLogsOverride, type QueueOrder } from '../../api/types';
import { AUTO_PROCESS_WINDOW } from '../../api/types';
import CollapsibleSection from '../../components/CollapsibleSection';
import TabPanelCard from '../../components/TabPanelCard';
import CopyButton from '../../components/CopyButton';
import SubscriberKeysPanel from '../../components/SubscriberKeysPanel';
import SearchableSectionGroup from '../../components/SearchableSectionGroup';
import { ExperimentalBadge } from '../../components/ExperimentalBadge';
import ToggleSwitch from '../../components/ToggleSwitch';
import TriStateSelect from '../../components/TriStateSelect';
import SegmentedToggle from '../../components/SegmentedToggle';
import SegmentActionToggle from '../../components/SegmentActionToggle';
import { subHeading } from '../../components/pageStyles';
import {
  SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS, SEGMENT_CATEGORY_DESCRIPTIONS, SEGMENT_ACTION_LABELS, DEFAULT_SEGMENT_ACTION, SEGMENT_ROW_GRID,
  SEGMENT_OVERRIDE_KEYS, SEGMENT_OVERRIDE_LABELS, SEGMENT_OVERRIDE_DESCRIPTIONS, SEGMENT_OVERRIDE_ACTION_LABELS,
  DEFAULT_SEGMENT_OVERRIDE_ACTIONS, SEGMENT_OVERRIDE_ACTIONS, SEGMENT_OVERRIDE_ACTION_ARIA_LABELS,
  type SegmentCategory, type SegmentAction, type SegmentOverrideKey, type SegmentOverrideAction,
} from '../../utils/segmentCategory';
import { WHISPER_LANGUAGES, labelForLanguage } from '../../utils/whisperLanguages';
import { useSyncFromQuery } from '../../hooks/useSyncFromQuery';
import { useDraftField, type DraftField } from '../../hooks/useDraftField';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { btnBase, btnGhost, btnPrimary, btnSecondary, btnOutline } from '../../components/buttonStyles';
import { ConfirmModal } from '../../components/Modal';
import SavedBadge from '../settings/SavedBadge';
import DraftNumberInput, { parseOptionalNumber } from '../../components/DraftNumberInput';
import { inputBase, labelBase, selectBase, textareaBase } from '../../components/fieldStyles';
import { LOW_AD_YIELD_ACTION_LABELS } from '../../utils/lowAdYield';
import { fromTri, GlobalOverrideRow, rowLabel, rowLabelTop, toTri } from './OverrideRows';
import { SkipPatternsField } from './SkipPatternsField';
import { UserAgentOverrideField } from './UserAgentOverrideField';
import { DemoDisabled } from '../../components/DemoDisabled';

// Matches MAX_RETENTION_DAYS_OVERRIDE in src/api/feeds.py.
const MAX_RETENTION_DAYS = 3650;

type RetentionMode = 'global' | 'archive' | 'custom';
import { badgeBase, tint } from '../../components/badgeStyles';
import { inheritLabel } from '../../utils/inheritLabel';
import { isSystemOneChapterRoute } from '../settings/systemoneWarnings';
import { BLOCK_REACH_HELP } from '../settings/AudioCueDetectionSection';
import { isLlmEnabled } from '../../hooks/useLlmEnabled';
import { GENERATE_AS_AUTO_NOTE, LlmDisabledNote, LlmGate } from '../settings/LlmGate';
import { feedCapabilities, KEEP_CONTENT_DISABLED_NOTE, PROCESSING_MODE_LABELS, PROCESSING_MODE_ORDER, processingModeHint } from './processingMode';

const rowLabelTopSm = `${rowLabel} sm:pt-0.5`;

interface Props {
  feed: Feed;
  slug: string;
}

// Props for the per-field cue override row. Defined at module scope so its
// identity is stable across parent renders (avoids remount on every keystroke).
interface CueOverrideRowProps {
  label: string;
  min: number;
  max: number;
  step: number;
  value: string;
  setValue: (v: string) => void;
  feedValue: number | null | undefined;
  hint: string;
  onBlur: () => void;
  disabled: boolean;
  placeholder?: string;
  description?: string;
  formatOverride?: (v: number) => string;
}

function CueOverrideRow({
  label, min, max, step, value, setValue, feedValue, hint, onBlur, disabled,
  placeholder = 'global', description, formatOverride = String,
}: CueOverrideRowProps) {
  const inputRow = (
    <div className="flex items-center gap-2 flex-wrap">
      <DraftNumberInput
        min={min} max={max} step={step}
        value={parseOptionalNumber(value)}
        fallback={null}
        parse={parseOptionalNumber}
        onChange={(v) => setValue(v === null ? '' : String(v))}
        placeholder={placeholder}
        onBlur={onBlur}
        disabled={disabled}
        ariaLabel={label}
        className="w-24"
      />
      <span className="text-xs text-muted-foreground">{hint}</span>
      {feedValue != null && (
        <span className={`${badgeBase} ${tint.blue}`}>
          Override: {formatOverride(feedValue)}
        </span>
      )}
    </div>
  );
  return (
    <div className={`flex flex-col sm:flex-row ${description ? 'sm:items-start' : 'sm:items-center'} gap-2 sm:gap-3 text-sm`}>
      <span className={`text-muted-foreground sm:w-32 shrink-0${description ? ' sm:pt-1.5' : ''}`}>{label}</span>
      {description ? (
        <div className="flex flex-col gap-1 flex-1 min-w-0">
          {inputRow}
          <p className="text-xs text-warning">{description}</p>
        </div>
      ) : inputRow}
    </div>
  );
}

interface TriStateRowProps {
  label: string;
  description: string;
  ariaLabel: string;
  value: boolean | null | undefined;
  onChange: (value: boolean | null) => void;
  inheritNote: string;
  disabled: boolean;
  divided?: boolean;
}

// Inherit / On / Off override row; value null or undefined follows the global setting.
function TriStateRow({ label, description, ariaLabel, value, onChange, inheritNote, disabled, divided = false }: TriStateRowProps) {
  return (
    <div className={`flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 sm:gap-3 text-sm${divided ? ' pt-2 border-t border-border' : ''}`}>
      <div className="min-w-0">
        <span className="text-muted-foreground block">{label}</span>
        <span className="text-xs text-muted-foreground block">{description}</span>
      </div>
      <div className="flex flex-col items-start sm:items-end gap-1">
        <SegmentedToggle
          value={value == null ? 'inherit' : value ? 'on' : 'off'}
          options={[
            { value: 'inherit', label: 'Inherit' },
            { value: 'on', label: 'On' },
            { value: 'off', label: 'Off' },
          ]}
          onChange={(v) => onChange(v === 'inherit' ? null : v === 'on')}
          disabled={disabled}
          ariaLabel={ariaLabel}
        />
        {value == null && <p className="text-xs text-muted-foreground">{inheritNote}</p>}
      </div>
    </div>
  );
}

// Per-feed segment row: label, description, toggle, and a phone-only note when following the global value.
function SegmentInheritRow({ label, description, followingLabel, children }: {
  label: string;
  description: string;
  followingLabel?: string;
  children: ReactNode;
}) {
  return (
    <div className={`${SEGMENT_ROW_GRID} text-sm`}>
      <div className="min-w-0">
        <span className="text-muted-foreground block">{label}</span>
        <span className="text-xs text-muted-foreground block">{description}</span>
      </div>
      <div className="flex flex-col items-start gap-1">
        {children}
        {/* The Inherit label drops the global action under sm to fit the segments on a phone. */}
        {followingLabel && (
          <p className="sm:hidden text-xs text-muted-foreground">
            Following the global setting (currently {followingLabel}).
          </p>
        )}
      </div>
    </div>
  );
}

function FeedSettingsPanel({ feed, slug }: Props) {
  const queryClient = useQueryClient();
  const [isEditingNetwork, setIsEditingNetwork] = useState(false);
  const [editNetworkOverride, setEditNetworkOverride] = useState<string>('');
  const [customNetwork, setCustomNetwork] = useState(false);
  const [editPlatformOverride, setEditPlatformOverride] = useState('');
  const [editAutoProcessOverride, setEditAutoProcessOverride] = useState<string>('global');
  const [editMaxEpisodes, setEditMaxEpisodes] = useState<string>('');
  const [isEditingSourceUrl, setIsEditingSourceUrl] = useState(false);
  const [editSourceUrl, setEditSourceUrl] = useState('');
  const [sourceUrlError, setSourceUrlError] = useState<string | null>(null);
  const [rerenderResult, setRerenderResult] = useState<RerenderSegmentsResult | null>(null);
  const [confirmRerender, setConfirmRerender] = useState(false);
  const [rerenderError, setRerenderError] = useState<string | null>(null);
  const [segmentActionError, setSegmentActionError] = useState<string | null>(null);
  const [durationFilterError, setDurationFilterError] = useState<string | null>(null);
  const minDurationField = useDraftField(feed, (f) =>
    f.minDurationSeconds == null ? '' : String(f.minDurationSeconds / 60));
  const maxDurationField = useDraftField(feed, (f) =>
    f.maxDurationSeconds == null ? '' : String(f.maxDurationSeconds / 60));
  // Local source of truth for the per-feed override map, not the `feed`
  // prop: the PATCH replaces the stored map outright with no server merge,
  // so building from a stale prop between edits would drop the earlier one.
  const [segmentOverrides, setSegmentOverrides] =
    useState<Partial<Record<SegmentCategory, SegmentAction>>>(feed.segmentCategoryActions ?? {});
  // Same contract for the override rows' per-feed map.
  const [overrideRowOverrides, setOverrideRowOverrides] =
    useState<Partial<Record<SegmentOverrideKey, SegmentOverrideAction>>>(feed.segmentOverrideActions ?? {});

  const { data: networks } = useQuery({
    queryKey: ['networks'],
    queryFn: getNetworks,
  });

  const { data: platforms } = useQuery({
    queryKey: ['platforms'],
    queryFn: getPlatforms,
    staleTime: 5 * 60_000,
  });
  const platformName = (id: string) => platforms?.find((p) => p.id === id)?.name ?? id;
  const hintIsPlatform = !!feed.daiPlatformHint && (platforms ?? []).some((p) => p.id === feed.daiPlatformHint);

  const { data: settings } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
  });
  // The switch only matters while the integration is on; a failed or pending read hides it.
  const { data: audiobookshelf } = useQuery({
    queryKey: AUDIOBOOKSHELF_QUERY_KEY,
    queryFn: getAudiobookshelfSettings,
    retry: false,
    staleTime: 5 * 60_000,
  });
  const unsupportedChapterRoute = isSystemOneChapterRoute(settings);
  const nativeChapterGenerationBlocked = unsupportedChapterRoute
    && (settings?.chaptersEnabled?.value ?? settings?.defaults?.chaptersEnabled ?? true);
  const inheritedChapterMode = settings?.chaptersMode?.value ?? 'auto';
  const llmDisabled = !isLlmEnabled(settings);

  // Cue-only mode needs at least one enabled ad-break-start and ad-break-end
  // template; fetched here to gray out the option before the user picks it.
  const { data: cueTemplates } = useQuery({
    queryKey: ['cueTemplates', slug],
    queryFn: () => listCueTemplates(slug),
  });
  const hasEnabledCueTemplate = (cueType: 'ad_break_start' | 'ad_break_end') =>
    (cueTemplates ?? []).some((t) => t.cueType === cueType && t.enabled);
  const cueOnlyEligible = hasEnabledCueTemplate('ad_break_start') && hasEnabledCueTemplate('ad_break_end');

  const globalLowAdYieldAction =
    (settings?.lowAdYieldAction?.value as LowAdYieldAction | undefined) ?? 'nothing';
  const globalLowAdYieldLabel = LOW_AD_YIELD_ACTION_LABELS[globalLowAdYieldAction]
    ?? LOW_AD_YIELD_ACTION_LABELS.nothing;

  // Retention 0 turns run log storage off everywhere, so the global option
  // has to say which way it currently falls.
  const globalRetentionDays = settings?.episodeLogRetentionDays?.value ?? 30;
  const globalEpisodeLogsLabel = globalRetentionDays > 0 ? 'keep logs' : 'off';

  // Storage retention is a separate setting from run log retention above.
  const globalStorageRetentionDays = settings?.retentionDays ?? 30;
  const globalStorageRetentionLabel = globalStorageRetentionDays > 0
    ? `${globalStorageRetentionDays} days` : 'never delete';

  // Keep-original lives on its own endpoint rather than the settings bundle.
  // Same key Settings.tsx uses so its keep-original mutation invalidates
  // this label too; a second key here would go stale on global toggles.
  const { data: audioSettings } = useQuery({
    queryKey: ['audio-settings'],
    queryFn: getAudioSettings,
  });
  const globalKeepOriginalLabel = audioSettings?.keepOriginalAudio === false
    ? 'discard' : 'keep';

  // Until the global values arrive the inherit labels say nothing about them,
  // so a wrong first value never flashes.
  const settingsReady = settings !== undefined;
  const audioReady = audioSettings !== undefined;
  const followingGlobalNote = (value: boolean) =>
    settingsReady ? `Following the global setting (currently ${value ? 'on' : 'off'}).` : 'Following the global setting.';

  const retentionMode: RetentionMode =
    feed.retentionDaysOverride == null ? 'global'
      : feed.retentionDaysOverride === 0 ? 'archive' : 'custom';

  const s = (v: number | null | undefined) => (v != null ? String(v) : '');

  // Per-field draft state; each useDraftField reseeds itself from `feed`
  // via useSyncFromQuery, skipping the reseed while the field is dirty.
  const cueScoreField = useDraftField(feed, (f) =>
    f.cueTemplateScoreOverride != null ? String(f.cueTemplateScoreOverride) : '');
  const pairMinField = useDraftField(feed, (f) => s(f.cuePairMinBreakOverride));
  const pairMaxField = useDraftField(feed, (f) => s(f.cuePairMaxBreakOverride));
  const pairFracField = useDraftField(feed, (f) => s(f.cuePairMaxBreakFractionOverride));
  const snapConfField = useDraftField(feed, (f) => s(f.cueSnapConfidenceOverride));
  const snapLeadField = useDraftField(feed, (f) => s(f.cueSnapLeadOverride));
  const snapLagField = useDraftField(feed, (f) => s(f.cueSnapLagOverride));
  const blockReachField = useDraftField(feed, (f) => s(f.cueBlockReachOverride));
  const maxAdDurField = useDraftField(feed, (f) => s(f.maxAdDurationOverride));
  const maxAdDurRejectField = useDraftField(feed, (f) => s(f.maxAdDurationRejectOverride));
  const introExclusionField = useDraftField(feed, (f) => s(f.adDetectionExcludeStartOverride));
  const autoProcessWindowField = useDraftField(feed, (f) => s(f.autoProcessMaxAgeHoursOverride));
  // Notes commit on Save, not blur: markClean runs in the mutation's onSuccess so
  // the button/badge update instantly. Dirty compare trims, so a whitespace-only edit isn't dirty.
  const notesField = useDraftField(feed, (f) => f.detectionNotes ?? '', (v) => v.trim());
  const chapterNotesField = useDraftField(feed, (f) => f.chapterNotes ?? '', (v) => v.trim());
  // Retention days edits stay local until blur. Committing per keystroke
  // would PATCH every intermediate digit (typing 365 sends 3, then 36) and
  // retention is the one field where an intermediate value deletes audio.
  const trimPatternField = useDraftField(feed, (f) => f.descriptionTrimPattern ?? '', (v) => v.trim());
  const retentionDaysField = useDraftField(feed, (f) =>
    f.retentionDaysOverride != null && f.retentionDaysOverride > 0 ? String(f.retentionDaysOverride) : '');
  useUnsavedChanges([cueScoreField, pairMinField, pairMaxField, pairFracField, snapConfField, snapLeadField,
    snapLagField, blockReachField, maxAdDurField, maxAdDurRejectField, introExclusionField, autoProcessWindowField,
    minDurationField, maxDurationField, trimPatternField, retentionDaysField, notesField, chapterNotesField]
    .some(field => field.dirty) || isEditingSourceUrl || isEditingNetwork);
  const [chapterNotesSaved, setChapterNotesSaved] = useState(false);
  const [chapterNotesError, setChapterNotesError] = useState<string | null>(null);
  const [detectionNotesSaved, setDetectionNotesSaved] = useState(false);
  const [detectionNotesError, setDetectionNotesError] = useState<string | null>(null);

  // Everything left here is not a single draft field's own concern: clearing
  // a stale notes error once the field is no longer dirty, and reseeding the
  // segment-override map, which has no dirty window since every click commits.
  useSyncFromQuery(feed, (f) => {
    if (!notesField.dirty) {
      setDetectionNotesError(null);
    }
    setSegmentOverrides(f.segmentCategoryActions ?? {});
    setOverrideRowOverrides(f.segmentOverrideActions ?? {});
  });

  const updateMutation = useMutation({
    mutationFn: (data: UpdateFeedPayload) => updateFeed(slug, data),
    onSuccess: (_data, variables) => {
      // Surface a newly-typed custom network in every other feed's dropdown.
      queryClient.invalidateQueries({ queryKey: ['networks'] });
      setIsEditingNetwork(false);
      if (variables && ('segmentCategoryActions' in variables || 'segmentOverrideActions' in variables)) {
        setSegmentActionError(null);
      }
    },
    // Rollback lives in each mutate() call's own onError (react-query v5 runs per-call callbacks alongside these)
    // so it restores the exact pre-edit snapshot, not the possibly-stale feed prop. onSettled always refetches so
    // a failed PATCH still reverts every other field to server truth.
    onSettled: () => Promise.all([
      queryClient.invalidateQueries({ queryKey: ['feed', slug] }),
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] }),
    ]),
  });

  const failedSave = (field: keyof UpdateFeedPayload) =>
    updateMutation.isError && updateMutation.variables && field in updateMutation.variables
      ? getErrorMessage(updateMutation.error, 'Could not save this setting.')
      : null;
  const queuePriorityError = failedSave('queuePriority');
  const queueOrderError = failedSave('queueOrder');

  // Separate from updateMutation, which closes the network editor on success and shows no error: a rejected
  // source URL (the backend validates by fetching the feed) must stay in edit mode with the reason inline.
  const sourceUrlMutation = useMutation({
    mutationFn: (url: string) => updateFeed(slug, { sourceUrl: url }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
      setIsEditingSourceUrl(false);
      setSourceUrlError(null);
    },
    onError: (e: Error) => setSourceUrlError(e.message),
  });

  // Full-map PATCH: each edit sends the whole override map built from segmentOverrides, not the feed prop.
  // Clearing the last override sends null, not {}, so the feed comes back with none. `prev` snapshots the
  // pre-edit state for rollback in onError.
  const setSegmentActionOverride = (category: SegmentCategory, action: SegmentAction) => {
    const prev = segmentOverrides;
    const next = { ...segmentOverrides, [category]: action };
    setSegmentOverrides(next);
    setSegmentActionError(null);
    updateMutation.mutate({ segmentCategoryActions: next }, {
      onError: (e) => {
        setSegmentOverrides(prev);
        setSegmentActionError(getErrorMessage(e, 'Could not update the segment action.'));
      },
    });
  };

  const clearSegmentActionOverride = (category: SegmentCategory) => {
    const prev = segmentOverrides;
    const next = { ...segmentOverrides };
    delete next[category];
    setSegmentOverrides(next);
    setSegmentActionError(null);
    updateMutation.mutate({
      segmentCategoryActions: Object.keys(next).length > 0 ? next : null,
    }, {
      onError: (e) => {
        setSegmentOverrides(prev);
        setSegmentActionError(getErrorMessage(e, 'Could not update the segment action.'));
      },
    });
  };

  // Full-map PATCH of the override rows, built from overrideRowOverrides like the category map above.
  const updateOverrideRow = (key: SegmentOverrideKey, choice: SegmentOverrideAction | 'inherit') => {
    const prev = overrideRowOverrides;
    const next = { ...overrideRowOverrides };
    if (choice === 'inherit') {
      if (!(key in next)) return;
      delete next[key];
    } else {
      next[key] = choice;
    }
    setOverrideRowOverrides(next);
    setSegmentActionError(null);
    updateMutation.mutate({
      segmentOverrideActions: Object.keys(next).length > 0 ? next : null,
    }, {
      onError: (e) => {
        setOverrideRowOverrides(prev);
        setSegmentActionError(getErrorMessage(e, 'Could not update the segment action.'));
      },
    });
  };

  const rerenderMutation = useMutation({
    mutationFn: () => rerenderSegments(slug),
    onSuccess: (result) => {
      setRerenderResult(result);
      setRerenderError(null);
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
    },
    onError: (e: unknown) => {
      setRerenderResult(null);
      setRerenderError(getErrorMessage(e, 'Could not re-render segments.'));
    },
  });

  const handleRerenderClick = () => setConfirmRerender(true);

  const startEditingSourceUrl = () => {
    setEditSourceUrl(feed.sourceUrl);
    setSourceUrlError(null);
    setIsEditingSourceUrl(true);
  };

  const saveSourceUrl = () => {
    const url = editSourceUrl.trim();
    if (!url) {
      setSourceUrlError('Source URL cannot be empty.');
      return;
    }
    if (url === feed.sourceUrl) {
      setIsEditingSourceUrl(false);
      setSourceUrlError(null);
      return;
    }
    sourceUrlMutation.mutate(url);
  };

  // markClean re-baselines the field the instant it commits (or reverts),
  // rather than waiting on the refetch this mutation's onSettled triggers.
  function commitNumber(
    draftField: DraftField,
    serverValue: number | null | undefined,
    field: keyof UpdateFeedPayload,
    parse: (s: string) => number,
    isValid: (v: number) => boolean,
  ) {
    const trimmed = draftField.value.trim();
    if (trimmed === '') {
      // Clearing the field: only mutate if there was actually a server value.
      if (serverValue != null) {
        updateMutation.mutate({ [field]: null });
      }
      draftField.markClean('');
      return;
    }
    const v = parse(trimmed);
    if (isValid(v)) {
      // Only send the PATCH when the normalized value differs from the server value.
      if (v !== serverValue) {
        updateMutation.mutate({ [field]: v });
      }
      // Normalizes the display (e.g. typed "20.0" over a server 20 becomes
      // "20") even with no PATCH sent, matching what a reload would show.
      draftField.markClean(String(v));
    } else {
      draftField.markClean(serverValue != null ? String(serverValue) : '');
    }
  }

  function commitFloat(
    draftField: DraftField,
    serverValue: number | null | undefined,
    field: keyof UpdateFeedPayload,
    lo: number,
    hi: number,
  ) {
    commitNumber(draftField, serverValue, field, parseFloat, (v) => !Number.isNaN(v) && v >= lo && v <= hi);
  }

  function commitInt(
    draftField: DraftField,
    serverValue: number | null | undefined,
    field: keyof UpdateFeedPayload,
    lo: number,
    hi: number,
  ) {
    commitNumber(draftField, serverValue, field, Number, (v) => Number.isInteger(v) && v >= lo && v <= hi);
  }

  const commitTrimPattern = () => {
    const next = trimPatternField.value.trim();
    if (next !== (feed.descriptionTrimPattern ?? '')) {
      updateMutation.mutate({ descriptionTrimPattern: next || null });
    }
    trimPatternField.markClean(next);
  };

  const saveDetectionNotes = () => {
    const next = notesField.value.trim() || null;
    setDetectionNotesError(null);
    updateMutation.mutate({ detectionNotes: next }, {
      onSuccess: () => {
        notesField.markClean(next ?? '');
        setDetectionNotesSaved(true);
      },
      onError: (e) => setDetectionNotesError(getErrorMessage(e, 'Could not save detection notes.')),
    });
  };

  const saveChapterNotes = () => {
    const next = chapterNotesField.value.trim() || null;
    setChapterNotesError(null);
    updateMutation.mutate({ chapterNotes: next }, {
      onSuccess: () => {
        chapterNotesField.markClean(next ?? '');
        setChapterNotesSaved(true);
      },
      onError: (e) => setChapterNotesError(getErrorMessage(e, 'Could not save chapter notes.')),
    });
  };

  const clearChapterNotes = () => {
    chapterNotesField.setValue('');
    setChapterNotesSaved(false);
    setChapterNotesError(null);
  };

  const clearDetectionNotes = () => {
    // Empties the draft without marking clean: Clear alone does not save,
    // so the field stays dirty (and protected from a reseed) until Save.
    notesField.setValue('');
    setDetectionNotesSaved(false);
    setDetectionNotesError(null);
  };

  const startEditingNetwork = () => {
    const override = feed.networkIdOverride || '';
    // Until the network list loads we cannot tell a known network from a custom
    // one, so default to the dropdown (a fallback option renders the value)
    // rather than misreading a known network as custom.
    const networksLoaded = networks !== undefined;
    const isKnown = (networks ?? []).some((n) => n.id === override);
    setEditNetworkOverride(override);
    setCustomNetwork(networksLoaded && override !== '' && !isKnown);
    setEditPlatformOverride(feed.daiPlatformOverride || '');
    if (feed.autoProcessOverride === true) {
      setEditAutoProcessOverride('enable');
    } else if (feed.autoProcessOverride === false) {
      setEditAutoProcessOverride('disable');
    } else {
      setEditAutoProcessOverride('global');
    }
    setEditMaxEpisodes(feed.maxEpisodes ? String(feed.maxEpisodes) : '');
    setIsEditingNetwork(true);
  };

  const saveNetworkEdit = () => {
    let autoProcessOverride: boolean | null = null;
    if (editAutoProcessOverride === 'enable') {
      autoProcessOverride = true;
    } else if (editAutoProcessOverride === 'disable') {
      autoProcessOverride = false;
    }

    const maxEp = editMaxEpisodes ? parseInt(editMaxEpisodes, 10) : null;
    const isLocalFeed = feed.feedType === 'local';
    let maxEpisodes: number | null = null;
    if (maxEp !== null && !isNaN(maxEp)) {
      // Local feeds: 0 (or empty, handled above) means uncapped; the server
      // bounds a positive value at 10000. Subscribed feeds keep the 10-500
      // clamp they've always had.
      maxEpisodes = isLocalFeed ? Math.max(0, Math.min(maxEp, 10000)) : Math.max(10, Math.min(maxEp, 500));
    }

    updateMutation.mutate({
      networkIdOverride: editNetworkOverride.trim() || null,
      daiPlatformOverride: editPlatformOverride || null,
      autoProcessOverride: autoProcessOverride,
      maxEpisodes,
    });
  };

  const processingMode = feed.processingMode ?? 'standard';
  const keepContentBlocked = llmDisabled && processingMode !== 'keep_content';
  const cueOnlyActive = processingMode === 'cue_only';
  // Local feeds have no upstream RSS, so source URL, title-blacklist, GUID scheme and cross-fetch differential
  // rows (upstream-only concerns) stay hidden. Processing controls (auto-process, language, cue tuning, etc.)
  // still apply.
  const isLocal = feed.feedType === 'local';
  const isOneOffs = isOneOffsFeed(feed);
  const isYouTube = feed.feedType === 'youtube';
  // Mirrors the server's stream eligibility: only standard and keep_content feeds stream, and never with the LLM off.
  const streamRowsVisible = !isYouTube && !llmDisabled && (processingMode === 'standard' || processingMode === 'keep_content');

  return (
    <div className="mb-6">
      <TabPanelCard
        title="Feed settings"
        subtitle="Source, processing, episode filters, chapters, and storage"
      >
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">Notes, source URL, and network edits need Save. Other controls apply when changed; numeric fields save when you leave the field.</p>
          <SearchableSectionGroup
            placeholder="Search feed settings..."
            ariaLabel="Search feed settings"
            clearLabel="Clear feed settings search"
          >

          <CollapsibleSection
            variant="subsection"
            title="Source and network"
            defaultOpen
            storageKey={`feed-source-${slug}`}
          >
            <div className="space-y-4 pt-1">
              {/* Network / DAI / Feed cap */}
              {isEditingNetwork ? (
                <div className="space-y-2 text-sm">
                  <div className="flex items-center gap-2">
                    <label htmlFor={`feed-network-${slug}`} className={`${labelBase} mb-0 w-16 shrink-0`}>Network</label>
                    <select
                      id={`feed-network-${slug}`}
                      value={customNetwork ? '__custom__' : editNetworkOverride}
                      onChange={(e) => {
                        const v = e.target.value;
                        if (v === '__custom__') {
                          setCustomNetwork(true);
                          setEditNetworkOverride('');
                        } else {
                          setCustomNetwork(false);
                          setEditNetworkOverride(v);
                        }
                      }}
                      className={`flex-1 min-w-0 ${selectBase}`}
                    >
                      <option value="">Auto-detect</option>
                      {networks?.map((network) => (
                        <option key={network.id} value={network.id}>
                          {network.name}
                        </option>
                      ))}
                      {editNetworkOverride && !customNetwork &&
                        !(networks ?? []).some((n) => n.id === editNetworkOverride) && (
                        <option value={editNetworkOverride}>{editNetworkOverride}</option>
                      )}
                      <option value="__custom__">Custom network...</option>
                    </select>
                  </div>
                  {customNetwork && (
                    <>
                      <div className="flex items-center gap-2">
                        <label htmlFor={`feed-network-name-${slug}`} className={`${labelBase} mb-0 w-16 shrink-0`}>Name</label>
                        <input
                          id={`feed-network-name-${slug}`}
                          type="text"
                          value={editNetworkOverride}
                          onChange={(e) => setEditNetworkOverride(e.target.value)}
                          placeholder="Network name"
                          className={`flex-1 min-w-0 ${inputBase}`}
                        />
                      </div>
                      <p className="text-xs text-muted-foreground sm:pl-[4.5rem]">
                        Feeds with the same name share cues.
                      </p>
                    </>
                  )}
                  <div className="flex items-center gap-2">
                    <label htmlFor={`feed-dai-${slug}`} className={`${labelBase} mb-0 w-16 shrink-0`}>Platform</label>
                    <select
                      id={`feed-dai-${slug}`}
                      value={editPlatformOverride}
                      onChange={(e) => setEditPlatformOverride(e.target.value)}
                      className={`flex-1 min-w-0 ${selectBase}`}
                    >
                      <option value="">
                        {inheritLabel('Auto-detect', feed.daiPlatform ? platformName(feed.daiPlatform) : 'none')}
                      </option>
                      {platforms?.map((platform) => (
                        <option key={platform.id} value={platform.id}>{platform.name}</option>
                      ))}
                      {editPlatformOverride && !(platforms ?? []).some((p) => p.id === editPlatformOverride) && (
                        <option value={editPlatformOverride}>{editPlatformOverride}</option>
                      )}
                    </select>
                  </div>
                  <div className="flex items-center gap-2">
                    <label htmlFor={`feed-cap-${slug}`} className={`${labelBase} mb-0 w-16 shrink-0`}>Feed cap</label>
                    <DraftNumberInput
                      id={`feed-cap-${slug}`}
                      value={parseOptionalNumber(editMaxEpisodes)}
                      fallback={null}
                      parse={parseOptionalNumber}
                      onChange={(v) => setEditMaxEpisodes(v === null ? '' : String(v))}
                      placeholder={isLocal ? 'unlimited' : '300'}
                      min={isLocal ? 0 : 10}
                      max={isLocal ? 10000 : 500}
                      step={1}
                      ariaLabel="Feed cap"
                      className="w-20"
                    />
                  </div>
                  {isLocal && (
                    <p className="text-xs text-muted-foreground sm:pl-[4.5rem]">
                      0 or empty serves every episode.
                    </p>
                  )}
                  <div className="flex gap-2">
                    <DemoDisabled>
                      <button
                        onClick={saveNetworkEdit}
                        disabled={updateMutation.isPending}
                        className={`${btnBase} ${btnPrimary}`}
                      >
                        {updateMutation.isPending ? 'Saving...' : 'Save'}
                      </button>
                    </DemoDisabled>
                    <button
                      onClick={() => setIsEditingNetwork(false)}
                      className={`${btnBase} ${btnSecondary}`}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <div className="flex items-center gap-3 flex-wrap text-sm">
                  {(feed.networkIdOverride || feed.networkId) && (
                    <span className={`${badgeBase} ${
                      feed.networkIdOverride
                        ? tint.warning
                        : tint.success
                    }`}>
                      {feed.networkIdOverride ? 'Override' : 'Detected'}: {feed.networkIdOverride || feed.networkId}
                    </span>
                  )}
                  {feed.daiPlatformOverride && (
                    <span className={`${badgeBase} ${tint.warning}`}>
                      Platform override: {platformName(feed.daiPlatformOverride)}
                    </span>
                  )}
                  {feed.daiPlatform && (
                    <span className={`${badgeBase} ${tint.purple}`}>
                      {feed.daiPlatformOverride ? 'Detected' : 'Platform'}: {platformName(feed.daiPlatform)}
                    </span>
                  )}
                  {!feed.daiPlatform && !feed.daiPlatformOverride && feed.daiPlatformHint && (
                    <>
                      <span
                        className={`${badgeBase} ${tint.neutral}`}
                        title="Found in feed text only. Not used until you set it as the platform."
                      >
                        Text hint: {feed.daiPlatformHint}
                      </span>
                      {hintIsPlatform && (
                        <DemoDisabled>
                          <button
                            onClick={() => updateMutation.mutate({ daiPlatformOverride: feed.daiPlatformHint })}
                            disabled={updateMutation.isPending}
                            className={`${btnBase} ${btnSecondary}`}
                          >
                            Use as platform
                          </button>
                        </DemoDisabled>
                      )}
                    </>
                  )}
                  <span className="text-muted-foreground">
                    Feed cap: <span className="text-foreground">
                      {feed.maxEpisodes || (isLocal ? 'unlimited' : 300)}
                    </span>
                  </span>
                  <button
                    onClick={startEditingNetwork}
                    className={`${btnBase} ${btnGhost}`}
                  >
                    {feed.networkIdOverride || feed.networkId || feed.daiPlatform || feed.daiPlatformOverride ? 'Edit' : 'Add network'}
                  </button>
                </div>
              )}

              {/* Source RSS URL (#484): the feed MinusPod pulls from, not the
                  URL subscribers use. Editable with validate-then-refresh.
                  Local and one-offs feeds have no upstream source. */}
              {!isLocal && !isOneOffs && (
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTopSm}>Source feed</span>
                {isEditingSourceUrl ? (
                  <div className="flex flex-col gap-1 flex-1 min-w-0">
                    <input
                      type="url"
                      aria-label="Source feed URL"
                      value={editSourceUrl}
                      onChange={(e) => setEditSourceUrl(e.target.value)}
                      placeholder="https://example.com/feed.xml"
                      className={`w-full min-w-0 ${inputBase}`}
                    />
                    <p className="text-xs text-warning">
                      Changes the source URL. Existing episodes are kept and matched by
                      GUID; the feed refreshes on save.
                    </p>
                    {sourceUrlError && (
                      <p className="text-xs text-destructive">{sourceUrlError}</p>
                    )}
                    <div className="flex gap-2">
                      <DemoDisabled>
                        <button
                          onClick={saveSourceUrl}
                          disabled={sourceUrlMutation.isPending}
                          className={`${btnBase} ${btnPrimary}`}
                        >
                          {sourceUrlMutation.isPending ? 'Validating...' : 'Save'}
                        </button>
                      </DemoDisabled>
                      <button
                        onClick={() => setIsEditingSourceUrl(false)}
                        disabled={sourceUrlMutation.isPending}
                        className={`${btnBase} ${btnSecondary}`}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="flex flex-col gap-1 flex-1 min-w-0">
                    <div className="flex items-center gap-2 min-w-0">
                      <code
                        className="text-xs bg-secondary px-2 py-1 rounded truncate min-w-0"
                        title={feed.sourceUrl}
                      >
                        {feed.sourceUrl}
                      </code>
                      <CopyButton text={feed.sourceUrl} label="Copy source URL" labelClassName="sr-only" />
                      {!isYouTube && (
                        <button
                          onClick={startEditingSourceUrl}
                          className={`${btnBase} ${btnGhost}`}
                        >
                          Edit
                        </button>
                      )}
                    </div>
                    <p className="text-xs text-muted-foreground">
                      The original feed MinusPod pulls episodes from. Not the URL you subscribe to.
                    </p>
                  </div>
                )}
              </div>
              )}
            </div>
          </CollapsibleSection>

          <CollapsibleSection
            variant="subsection"
            title="Security"
            storageKey={`feed-security-${slug}`}
          >
            <div className="space-y-3 pt-1">
              <p className="text-sm text-muted-foreground">
                A separate feed URL per subscriber. Revoking one leaves the others working.
              </p>
              <SubscriberKeysPanel slug={slug} />
            </div>
          </CollapsibleSection>

          <CollapsibleSection
            variant="subsection"
            title="Processing"
            defaultOpen
            storageKey={`feed-processing-${slug}`}
          >
            <div className="space-y-4 pt-1">
              {/* Detection notes (#709): free text appended to the LLM prompt context. */}
              <LlmGate disabled={llmDisabled} id="feed-detection-notes" className="flex flex-col gap-1 text-sm">
                <label htmlFor="detection-notes" className={`${labelBase} mb-0`}>Detection notes</label>
                <textarea
                  id="detection-notes"
                  value={notesField.value}
                  maxLength={1000}
                  rows={3}
                  onChange={(e) => {
                    notesField.setValue(e.target.value);
                    setDetectionNotesError(null);
                  }}
                  placeholder="What only this show does, e.g. host-read ads start right after 'a word from our sponsors'."
                  className={`w-full resize-y placeholder:text-muted-foreground ${textareaBase}`}
                  aria-describedby="detection-notes-help"
                />
                <p id="detection-notes-help" className="flex justify-between gap-2 text-xs text-muted-foreground">
                  <span>Sent to the model with every episode of this feed.</span>
                  <span className="tabular-nums shrink-0">{notesField.value.length} / 1000</span>
                </p>
                <div className="flex items-center gap-2">
                  <DemoDisabled>
                    <button
                      onClick={saveDetectionNotes}
                      disabled={!notesField.dirty || updateMutation.isPending}
                      aria-label="Save detection notes"
                      className={`${btnBase} ${btnPrimary}`}
                    >
                      {updateMutation.isPending ? 'Saving...' : 'Save'}
                    </button>
                  </DemoDisabled>
                  <button
                    onClick={clearDetectionNotes}
                    disabled={notesField.value === ''}
                    aria-label="Clear detection notes"
                    className={`${btnBase} ${btnOutline}`}
                  >
                    Clear
                  </button>
                  {detectionNotesSaved && !notesField.dirty && !detectionNotesError && <SavedBadge />}
                </div>
                {detectionNotesError && (
                  <p className="text-xs text-destructive">{detectionNotesError}</p>
                )}
              </LlmGate>

              {/* Auto-process control */}
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 text-sm">
                <label htmlFor={`feed-autoprocess-${slug}`} className={rowLabel}>Auto-process</label>
                <div className="flex items-center gap-2 flex-wrap">
                  <TriStateSelect
                    id={`feed-autoprocess-${slug}`}
                    ariaLabel="Auto-process"
                    value={feed.autoProcessOverride}
                    onChange={(next) => updateMutation.mutate({ autoProcessOverride: next })}
                    disabled={updateMutation.isPending}
                    className={`flex-1 sm:flex-none min-w-0 ${selectBase}`}
                  />
                  {feed.autoProcessOverride !== null && feed.autoProcessOverride !== undefined && (
                    <span className={`${badgeBase} ${
                      feed.autoProcessOverride
                        ? tint.success
                        : tint.destructive
                    }`}>
                      {feed.autoProcessOverride ? 'Enabled' : 'Disabled'}
                    </span>
                  )}
                </div>
              </div>

              <CueOverrideRow label="Auto-process window" min={AUTO_PROCESS_WINDOW.min} max={AUTO_PROCESS_WINDOW.max} step={1}
                value={autoProcessWindowField.value} setValue={autoProcessWindowField.setValue}
                feedValue={feed.autoProcessMaxAgeHoursOverride}
                hint="hours, empty = global"
                placeholder={String(settings?.autoProcessMaxAgeHours?.value ?? AUTO_PROCESS_WINDOW.default)}
                disabled={updateMutation.isPending}
                formatOverride={(v) => `${v} h`}
                onBlur={() => commitInt(autoProcessWindowField, feed.autoProcessMaxAgeHoursOverride,
                  'autoProcessMaxAgeHoursOverride', AUTO_PROCESS_WINDOW.min, AUTO_PROCESS_WINDOW.max)} />

              {/* Single preset canonicalizing detectionMode/skipAdDetection/passthroughEnabled;
                  those legacy fields stay available for external API callers. */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <label htmlFor="processing-mode" className={`${labelBase} mb-0 whitespace-nowrap sm:w-32 shrink-0 sm:pt-1.5`}>
                  Processing mode
                </label>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    id="processing-mode"
                    value={processingMode}
                    onChange={(e) => updateMutation.mutate({
                      processingMode: e.target.value as UpdateFeedPayload['processingMode'],
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase} pl-2`}
                    aria-describedby={keepContentBlocked ? 'processing-mode-help processing-mode-llm-disabled' : 'processing-mode-help'}
                  >
                    {PROCESSING_MODE_ORDER.filter((m) => m !== 'direct' || feedCapabilities(feed).canPickDirect || processingMode === 'direct').map((m) => (
                      <option key={m} value={m} disabled={(m === 'cue_only' && !cueOnlyEligible) || (m === 'keep_content' && llmDisabled && processingMode !== 'keep_content')}>
                        {PROCESSING_MODE_LABELS[m]}
                      </option>
                    ))}
                  </select>
                  {!cueOnlyEligible && (
                    <p className="text-xs text-muted-foreground">
                      Cue-only needs an enabled ad-break start template and end template.
                      Mark one of each in the Audio cues tab.
                    </p>
                  )}
                  <p id="processing-mode-help" className={`text-xs ${processingModeHint(processingMode, !llmDisabled).warning ? 'text-warning' : 'text-muted-foreground'}`}>
                    {processingModeHint(processingMode, !llmDisabled).text}
                  </p>
                  {keepContentBlocked && (
                    <p id="processing-mode-llm-disabled" className="text-xs text-muted-foreground">{KEEP_CONTENT_DISABLED_NOTE}</p>
                  )}
                  {processingMode === 'cue_only' && (
                    <div className="flex flex-col gap-3 pt-1">
                      <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3">
                        <label htmlFor="cue-only-safety" className={`${labelBase} mb-0 whitespace-nowrap sm:w-32 shrink-0`}>
                          Cue-only safety
                        </label>
                        <select
                          id="cue-only-safety"
                          value={feed.cueOnlySafety ?? 'hold_new'}
                          onChange={(e) => updateMutation.mutate({
                            cueOnlySafety: e.target.value as NonNullable<UpdateFeedPayload['cueOnlySafety']>,
                          })}
                          disabled={updateMutation.isPending}
                          className={`self-start min-w-0 disabled:opacity-50 ${selectBase}`}
                        >
                          <option value="hold_new">Hold new templates for review</option>
                          <option value="auto_cut">Auto-cut at high confidence</option>
                        </select>
                      </div>
                      <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3">
                        <span className={rowLabelTopSm}>
                          Transcription
                        </span>
                        <div className="flex flex-col gap-1 flex-1 min-w-0">
                          <label className="flex items-center gap-2 cursor-pointer">
                            <ToggleSwitch
                              checked={feed.skipTranscription === true}
                              onChange={(v) => updateMutation.mutate({ skipTranscription: v })}
                              disabled={updateMutation.isPending}
                              ariaLabel="Skip transcription"
                            />
                            <span>Skip transcription</span>
                          </label>
                          <p className="text-xs text-warning">
                            No generated chapters, transcript search or subtitles. The show's own
                            chapters still shift to match the cut audio.
                          </p>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* Per-feed auto-process queue priority (#625) */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Queue priority</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.queuePriority || 'normal'}
                    onChange={(e) => updateMutation.mutate({
                      queuePriority: e.target.value as 'high' | 'normal' | 'low',
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Queue priority"
                    aria-describedby={queuePriorityError ? 'feed-queue-priority-help feed-queue-priority-error' : 'feed-queue-priority-help'}
                    aria-invalid={queuePriorityError ? true : undefined}
                  >
                    <option value="high">High</option>
                    <option value="normal">Normal</option>
                    <option value="low">Low</option>
                  </select>
                  <p id="feed-queue-priority-help" className="text-xs text-muted-foreground">
                    High runs before other queued episodes; Low runs only when nothing else waits.
                    New episodes and manual reprocesses get a boost.
                  </p>
                  {queuePriorityError && <p id="feed-queue-priority-error" role="alert" className="text-xs text-destructive">{queuePriorityError}</p>}
                </div>
              </div>

              {/* Per-feed processing order override (#997); null follows the global setting */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Processing order</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.queueOrder ?? ''}
                    onChange={(e) => updateMutation.mutate({
                      queueOrder: e.target.value === '' ? null : (e.target.value as QueueOrder),
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Processing order"
                    aria-describedby={queueOrderError ? 'feed-queue-order-help feed-queue-order-error' : 'feed-queue-order-help'}
                    aria-invalid={queueOrderError ? true : undefined}
                  >
                    <option value="">
                      {settings?.queueOrder
                        ? `Use default (${queueOrderLabel(settings.queueOrder.value)})`
                        : 'Use default'}
                    </option>
                    {queueOrderChoices(settings?.queueOrder?.options, feed.queueOrder).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                  <p id="feed-queue-order-help" className="text-xs text-muted-foreground">
                    Order for this feed's queued episodes. Priorities still come first.
                  </p>
                  {queueOrderError && <p id="feed-queue-order-error" role="alert" className="text-xs text-destructive">{queueOrderError}</p>}
                </div>
              </div>

              {/* Per-feed low-ad-yield action override */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Low ad yield</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.lowAdYieldAction ?? ''}
                    onChange={(e) => updateMutation.mutate({
                      lowAdYieldAction: e.target.value === ''
                        ? null : (e.target.value as LowAdYieldAction),
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Low ad yield action"
                  >
                    <option value="">{inheritLabel('Use global', settingsReady ? globalLowAdYieldLabel : undefined)}</option>
                    {(Object.keys(LOW_AD_YIELD_ACTION_LABELS) as LowAdYieldAction[]).map((action) => (
                      <option key={action} value={action}>{LOW_AD_YIELD_ACTION_LABELS[action]}</option>
                    ))}
                  </select>
                  <p className="text-xs text-muted-foreground">
                    When an episode finishes with far less ad time removed than this feed usually
                    yields, runs this action once per episode.
                  </p>
                </div>
              </div>

              {/* Per-feed transcription language override */}
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 text-sm">
                <label htmlFor={`feed-language-${slug}`} className={rowLabel}>Language</label>
                <div className="flex items-center gap-2 flex-wrap">
                  <select
                    id={`feed-language-${slug}`}
                    aria-label="Language"
                    value={feed.languageOverride ?? ''}
                    onChange={(e) => {
                      const v = e.target.value;
                      updateMutation.mutate({ languageOverride: v === '' ? null : v });
                    }}
                    disabled={updateMutation.isPending}
                    className={`flex-1 sm:flex-none min-w-0 disabled:opacity-50 ${selectBase}`}
                  >
                    <option value="">Global default</option>
                    <option value="auto">Auto-detect (multilingual)</option>
                    {WHISPER_LANGUAGES.map((l) => (
                      <option key={l.code} value={l.code}>
                        {l.name} ({l.code})
                      </option>
                    ))}
                  </select>
                  {feed.languageOverride && (
                    <span className={`${badgeBase} ${tint.blue}`}>
                      Override: {labelForLanguage(feed.languageOverride)}
                    </span>
                  )}
                </div>
              </div>
            </div>
          </CollapsibleSection>

          {!isLocal && (
          <CollapsibleSection
            variant="subsection"
            title="Episode filters"
            subtitle="Skip automatic processing by title, description, or duration"
            defaultOpen
            storageKey={`feed-filters-${slug}`}
          >
            <div className="space-y-4 pt-1">
              <SkipPatternsField
                label="Skip episodes by title:"
                patterns={feed.titleSkipPatterns}
                inputAriaLabel="New title pattern"
                placeholder="Bonus Episode *"
                hint="Match the whole title, ignoring case. Use * as a wildcard, for example Bonus Episode *."
                disabled={updateMutation.isPending}
                onAdd={(next, callbacks) => updateMutation.mutate({ titleSkipPatterns: next }, callbacks)}
                onRemove={(next, callbacks) => updateMutation.mutate({ titleSkipPatterns: next }, callbacks)}
              />

              <SkipPatternsField
                label="Only include episodes by title:"
                patterns={feed.titleIncludePatterns}
                addButtonAriaLabel="Add include pattern"
                inputAriaLabel="New include pattern"
                placeholder="Show A *"
                hint="When set, episodes whose title matches none of these patterns are skipped. Skip patterns still apply."
                disabled={updateMutation.isPending}
                onAdd={(next, callbacks) => updateMutation.mutate({ titleIncludePatterns: next }, callbacks)}
                onRemove={(next, callbacks) => updateMutation.mutate({ titleIncludePatterns: next }, callbacks)}
              />

              <SkipPatternsField
                label="Skip episodes by description:"
                patterns={feed.descriptionSkipPatterns}
                addButtonAriaLabel="Add description pattern"
                inputAriaLabel="New description pattern"
                placeholder="*This is a preview*"
                hint="Match the whole description text (HTML removed, case ignored). Use * as a wildcard, for example *This is a preview*."
                disabled={updateMutation.isPending}
                onAdd={(next, callbacks) => updateMutation.mutate({ descriptionSkipPatterns: next }, callbacks)}
                onRemove={(next, callbacks) => updateMutation.mutate({ descriptionSkipPatterns: next }, callbacks)}
              />

              <div className="space-y-2 text-sm">
                <div className="grid grid-cols-2 items-end gap-3 max-w-xs">
                  {([
                    ['Minimum (minutes)', minDurationField],
                    ['Maximum (minutes)', maxDurationField],
                  ] as const).map(([label, field]) => (
                    <label key={label} className="flex min-w-0 flex-col gap-1.5">
                      <span className={labelBase}>{label}</span>
                      <DraftNumberInput
                        value={parseOptionalNumber(field.value)}
                        fallback={null}
                        min={0}
                        step="any"
                        parse={parseOptionalNumber}
                        onChange={(value) => field.setValue(value == null ? '' : String(value))}
                        placeholder="No limit"
                        ariaLabel={label}
                        disabled={updateMutation.isPending}
                        className="w-full"
                      />
                    </label>
                  ))}
                </div>
                <p className="text-xs text-muted-foreground">
                  Unknown durations are kept. Manual reprocessing overrides filters.
                </p>
                {durationFilterError && <p role="alert" className="text-xs text-destructive">{durationFilterError}</p>}
                <DemoDisabled>
                  <button
                    type="button"
                    disabled={updateMutation.isPending || (!minDurationField.dirty && !maxDurationField.dirty)}
                    className={`${btnBase} ${btnSecondary}`}
                    onClick={() => {
                      const minimum = parseOptionalNumber(minDurationField.value);
                      const maximum = parseOptionalNumber(maxDurationField.value);
                      if ((minimum != null && minimum < 0) || (maximum != null && maximum < 0)) {
                        setDurationFilterError('Duration limits must be 0 minutes or greater.');
                        return;
                      }
                      if ((minimum != null && !Number.isFinite(minimum * 60))
                        || (maximum != null && !Number.isFinite(maximum * 60))) {
                        setDurationFilterError('Duration limits must be finite numbers.');
                        return;
                      }
                      if (minimum != null && maximum != null && minimum > maximum) {
                        setDurationFilterError('Minimum duration must not exceed maximum duration.');
                        return;
                      }
                      setDurationFilterError(null);
                      updateMutation.mutate({
                        minDurationSeconds: minimum == null ? null : minimum * 60,
                        maxDurationSeconds: maximum == null ? null : maximum * 60,
                      }, {
                        onSuccess: () => {
                          minDurationField.markClean(minDurationField.value);
                          maxDurationField.markClean(maxDurationField.value);
                        },
                        onError: (error) => setDurationFilterError(getErrorMessage(error, 'Could not save duration limits.')),
                      });
                    }}
                  >
                    Save duration limits
                  </button>
                </DemoDisabled>
              </div>

              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>
                  Skipped episodes
                </span>
                <select
                  value={feed.titleSkipAction ?? 'serve_original'}
                  onChange={(e) => updateMutation.mutate({
                    titleSkipAction: e.target.value as UpdateFeedPayload['titleSkipAction'],
                  })}
                  disabled={updateMutation.isPending}
                  className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                  aria-label="Skipped episodes"
                >
                  <option value="serve_original">Keep in feed with original audio</option>
                  <option value="hide">Hide from feed</option>
                </select>
              </div>
            </div>
          </CollapsibleSection>
          )}

          <CollapsibleSection
            variant="subsection"
            title="Chapters"
            defaultOpen
            storageKey={`feed-chapters-${slug}`}
          >
            <div className="space-y-4 pt-1">
              {/* Per-feed chapter mode */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Chapters</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.chaptersMode ?? ''}
                    onChange={(e) => {
                      const next = e.target.value === '' ? null : e.target.value as 'auto' | 'generate' | 'off';
                      if (nativeChapterGenerationBlocked && (next ?? inheritedChapterMode) !== 'off') return;
                      updateMutation.mutate({ chaptersMode: next });
                    }}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Chapters"
                    aria-describedby={llmDisabled ? 'feed-chapters-llm-disabled' : undefined}
                  >
                    <option value="" disabled={nativeChapterGenerationBlocked && inheritedChapterMode !== 'off'}>{inheritLabel('Inherit global', settingsReady ? inheritedChapterMode : undefined)}</option>
                    <option value="auto" disabled={nativeChapterGenerationBlocked}>Auto</option>
                    <option value="generate" disabled={nativeChapterGenerationBlocked || llmDisabled}>Always generate</option>
                    <option value="off">Off</option>
                  </select>
                  <p className="text-xs text-muted-foreground">
                    Auto keeps the podcast&apos;s own chapters with timestamps shifted to
                    the ad-free audio, and generates chapters when an episode has too
                    few. Always generate replaces them; Off leaves them untouched.
                  </p>
                  {llmDisabled && <LlmDisabledNote id="feed-chapters-llm-disabled" className="text-xs" text={(feed.chaptersMode ?? inheritedChapterMode) === 'generate' ? GENERATE_AS_AUTO_NOTE : undefined} />}
                  {unsupportedChapterRoute && <p role="status" className="text-xs text-warning">System One cannot generate chapters. Select a chat provider and model.</p>}
                </div>
              </div>

              <LlmGate disabled={llmDisabled} id="feed-chapter-notes" describedBy="feed-chapters-llm-disabled" className="flex flex-col gap-1 text-sm">
                <label htmlFor="chapter-notes" className={`${labelBase} mb-0`}>Chapter notes</label>
                <textarea
                  id="chapter-notes"
                  value={chapterNotesField.value}
                  maxLength={1000}
                  rows={3}
                  onChange={(e) => {
                    chapterNotesField.setValue(e.target.value);
                    setChapterNotesError(null);
                  }}
                  placeholder="Make listener donations their own chapter."
                  className={`w-full resize-y placeholder:text-muted-foreground ${textareaBase}`}
                  aria-describedby="chapter-notes-help"
                />
                <p id="chapter-notes-help" className="flex justify-between gap-2 text-xs text-muted-foreground">
                  <span>Added to every chapter request for this feed.</span>
                  <span className="tabular-nums shrink-0">{chapterNotesField.value.length} / 1000</span>
                </p>
                <div className="flex items-center gap-2">
                  <DemoDisabled>
                    <button
                      onClick={saveChapterNotes}
                      disabled={!chapterNotesField.dirty || updateMutation.isPending}
                      aria-label="Save chapter notes"
                      className={`${btnBase} ${btnPrimary}`}
                    >
                      {updateMutation.isPending ? 'Saving...' : 'Save'}
                    </button>
                  </DemoDisabled>
                  <button
                    onClick={clearChapterNotes}
                    disabled={chapterNotesField.value === ''}
                    aria-label="Clear chapter notes"
                    className={`${btnBase} ${btnOutline}`}
                  >
                    Clear
                  </button>
                  {chapterNotesSaved && !chapterNotesField.dirty && !chapterNotesError && <SavedBadge />}
                </div>
                {chapterNotesError && (
                  <p className="text-xs text-destructive">{chapterNotesError}</p>
                )}
              </LlmGate>

              <LlmGate disabled={llmDisabled} id="feed-show-notes-chapters" describedBy="feed-chapters-llm-disabled" className="flex flex-col gap-1 text-sm">
                <label className="flex items-center gap-2 cursor-pointer">
                  <ToggleSwitch
                    checked={feed.showNotesChapters !== false}
                    onChange={(showNotesChapters) => updateMutation.mutate({ showNotesChapters })}
                    disabled={updateMutation.isPending}
                    ariaLabel="Chapters from show notes"
                  />
                  <span>Chapters from show notes</span>
                </label>
                <p className="text-xs text-muted-foreground">
                  Use the description&apos;s timestamps as chapters when it lists three or more.
                </p>
              </LlmGate>

              {/* Per-feed chapter list in descriptions (#720) */}
              <GlobalOverrideRow
                label="Chapter list"
                ariaLabel="Chapters in descriptions"
                value={feed.chaptersInNotes}
                globalOn={settingsReady ? !!settings.chaptersInNotes?.value : undefined}
                disabled={updateMutation.isPending}
                onChange={(chaptersInNotes) => updateMutation.mutate({ chaptersInNotes })}
              >
                Appends the chapter list to each episode&apos;s description, so apps
                show it before playback.
              </GlobalOverrideRow>

              <GlobalOverrideRow
                label="Processing summary"
                ariaLabel="Processing summary in descriptions"
                value={feed.processingSummaryInNotes}
                globalOn={settingsReady ? !!settings.processingSummaryInNotes?.value : undefined}
                disabled={updateMutation.isPending}
                onChange={(processingSummaryInNotes) => updateMutation.mutate({ processingSummaryInNotes })}
              >
                Adds what was removed and the processing mode.
              </GlobalOverrideRow>

              <GlobalOverrideRow
                label="Review links"
                ariaLabel="Review links in descriptions"
                value={feed.reviewLinksInNotes}
                globalOn={settingsReady ? !!settings.reviewLinksInNotes?.value : undefined}
                disabled={updateMutation.isPending}
                onChange={(reviewLinksInNotes) => updateMutation.mutate({ reviewLinksInNotes })}
              >
                Add episode page, thumbs up and thumbs down links to each processed
                episode's description.
              </GlobalOverrideRow>

              {processingMode === 'skip_detection' && (
                <GlobalOverrideRow
                  label="Publisher assets"
                  ariaLabel="Use publisher transcript and chapters"
                  value={feed.usePublisherAssets}
                  globalOn={settingsReady ? !!settings.usePublisherAssets?.value : undefined}
                  disabled={updateMutation.isPending}
                  onChange={(usePublisherAssets) => updateMutation.mutate({ usePublisherAssets })}
                >
                  Use the publisher&apos;s transcript and chapters when they fit the audio.
                </GlobalOverrideRow>
              )}

            </div>
          </CollapsibleSection>

          <CollapsibleSection
            variant="subsection"
            title="Chapter trim"
            subtitle="Cut a span whose chapter title matches a pattern"
            defaultOpen
            storageKey={`feed-chapter-trim-${slug}`}
          >
            <div className="space-y-4 pt-1">
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <label htmlFor="description-trim-pattern" className={`${labelBase} mb-0 sm:w-32 shrink-0 sm:pt-2`}>
                  Chapter title pattern
                </label>
                <div className="flex flex-col gap-2 flex-1 min-w-0">
                  <input
                    id="description-trim-pattern"
                    type="text"
                    value={trimPatternField.value}
                    onChange={(e) => trimPatternField.setValue(e.target.value)}
                    onBlur={commitTrimPattern}
                    onKeyDown={(e) => { if (e.key === 'Enter') commitTrimPattern(); }}
                    maxLength={200}
                    placeholder="*Throwback*"
                    disabled={updateMutation.isPending}
                    aria-label="Chapter title pattern"
                    className={`${inputBase} w-full max-w-sm`}
                  />
                  <select
                    value={feed.descriptionTrimMode ?? 'to_end'}
                    onChange={(e) => updateMutation.mutate({
                      descriptionTrimMode: e.target.value as UpdateFeedPayload['descriptionTrimMode'],
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Trim mode"
                  >
                    <option value="to_end">Cut to the end of the episode</option>
                    <option value="to_next">Cut until the next chapter</option>
                  </select>
                  <p className="text-xs text-muted-foreground">
                    Matches chapter titles from description timestamps or episode chapters, ignoring case. Use * as a wildcard, for example *Throwback*.
                  </p>
                </div>
              </div>
              {(processingMode === 'standard' || processingMode === 'keep_content')
                && !!feed.descriptionTrimPattern?.trim() && (
                <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                  <span className={rowLabelTopSm}>
                    Transcription
                  </span>
                  <div className="flex flex-col gap-1 flex-1 min-w-0">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <ToggleSwitch
                        checked={feed.skipTranscription === true}
                        onChange={(v) => updateMutation.mutate({ skipTranscription: v })}
                        disabled={updateMutation.isPending}
                        ariaLabel="Skip transcription"
                      />
                      <span>Skip transcription</span>
                    </label>
                    <p className="text-xs text-warning">
                      Episodes with a matching chapter skip transcription and ad detection.
                      Unmarked ads stay in.
                    </p>
                  </div>
                </div>
              )}
            </div>
          </CollapsibleSection>

          <CollapsibleSection
            variant="subsection"
            title="Served feed and storage"
            defaultOpen
            storageKey={`feed-output-${slug}`}
          >
            <div className="space-y-4 pt-1">
              <GlobalOverrideRow
                label="Replacement sound"
                ariaLabel="Replacement sound"
                value={feed.audioReplacementSoundOverride == null ? null : feed.audioReplacementSoundOverride ? 'on' : 'off'}
                globalOn={settingsReady ? settings.audioReplacementSoundEnabled?.value ?? true : undefined}
                disabled={updateMutation.isPending}
                onChange={(value) => updateMutation.mutate({ audioReplacementSoundOverride: value === null ? null : value === 'on' })}
              >
                Insert a sound where audio is removed.
              </GlobalOverrideRow>
              <GlobalOverrideRow
                label="MP3 stream copy"
                ariaLabel="MP3 stream copy"
                value={feed.audioMp3StreamCopyOverride == null ? null : feed.audioMp3StreamCopyOverride ? 'on' : 'off'}
                globalOn={settingsReady ? settings.audioMp3StreamCopyEnabled?.value ?? false : undefined}
                disabled={updateMutation.isPending}
                onChange={(value) => updateMutation.mutate({ audioMp3StreamCopyOverride: value === null ? null : value === 'on' })}
              >
                Tries compatible MP3 cuts; otherwise re-encodes.
              </GlobalOverrideRow>
              <GlobalOverrideRow
                label="Audio leveling"
                ariaLabel="Audio leveling"
                value={feed.audioNormalizeOverride == null ? null : feed.audioNormalizeOverride ? 'on' : 'off'}
                globalOn={settingsReady ? settings.audioNormalizeEnabled?.value ?? false : undefined}
                disabled={updateMutation.isPending}
                onChange={(value) => updateMutation.mutate({ audioNormalizeOverride: value === null ? null : value === 'on' })}
              >
                Evens out quiet and loud passages. Intensity stays global.
              </GlobalOverrideRow>
              {streamRowsVisible && (
                <GlobalOverrideRow
                  label="Streaming"
                  ariaLabel="Streaming"
                  value={feed.streamJitOverride == null ? null : feed.streamJitOverride ? 'on' : 'off'}
                  globalOn={settingsReady ? !!settings.streamJitEnabled?.value : undefined}
                  disabled={updateMutation.isPending}
                  onChange={(value) => updateMutation.mutate({ streamJitOverride: value === null ? null : value === 'on' })}
                >
                  Play unprocessed episodes while they process. Apps that download in the background keep the streamed preview.
                  {settingsReady && (settings.streamSlots?.value ?? settings.defaults?.streamSlots ?? 1) === 0 && (
                    <span className="mt-1 block text-warning">
                      Concurrent streams is set to 0 in Settings, so streaming stays off until at least one slot is enabled.
                    </span>
                  )}
                </GlobalOverrideRow>
              )}
              {streamRowsVisible && (
                <GlobalOverrideRow
                  label="Full process"
                  ariaLabel="Full process after a stream"
                  value={feed.streamFollowupOverride == null ? null : feed.streamFollowupOverride ? 'on' : 'off'}
                  globalOn={settingsReady ? settings.streamFollowupEnabled?.value ?? true : undefined}
                  disabled={updateMutation.isPending}
                  onChange={(value) => updateMutation.mutate({ streamFollowupOverride: value === null ? null : value === 'on' })}
                >
                  Off keeps the streamed audio and skips the full run. A failed stream still gets one.
                </GlobalOverrideRow>
              )}
              <GlobalOverrideRow
                label="Media address"
                ariaLabel="Media address"
                value={toTri(feed.mediaAddressOverride)}
                disabled={updateMutation.isPending}
                onChange={(value) => updateMutation.mutate({ mediaAddressOverride: fromTri(value) })}
              >
                Use the media address for this feed&apos;s episode files if one is set. Off keeps them on the feed address.
              </GlobalOverrideRow>
              {/* Hide unprocessed episodes from the served feed. Local feeds list every episode and ignore it. */}
              {!isLocal && (
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 text-sm">
                <label htmlFor={`feed-hide-unprocessed-${slug}`} className={rowLabel}>Hide unprocessed</label>
                <div className="flex items-center gap-2 flex-wrap">
                  <TriStateSelect
                    id={`feed-hide-unprocessed-${slug}`}
                    ariaLabel="Hide unprocessed"
                    value={feed.onlyExposeProcessedEpisodes}
                    onChange={(next) => updateMutation.mutate({ onlyExposeProcessedEpisodes: next })}
                    disabled={updateMutation.isPending}
                    className={`w-full sm:w-auto sm:flex-none min-w-0 ${selectBase}`}
                  />
                  {feed.onlyExposeProcessedEpisodes !== null && feed.onlyExposeProcessedEpisodes !== undefined && (
                    <span className={`${badgeBase} ${
                      feed.onlyExposeProcessedEpisodes
                        ? tint.success
                        : tint.destructive
                    }`}>
                      {feed.onlyExposeProcessedEpisodes ? 'Hiding' : 'Showing all'}
                    </span>
                  )}
                </div>
              </div>
              )}

              {/* Hold new episodes out of the served feed until approved. */}
              {!isLocal && (
                <TriStateRow
                  label="Require manual approval"
                  description="Processed episodes stay out of the served feed until you approve them."
                  ariaLabel="Require manual approval"
                  value={feed.requireManualApproval}
                  onChange={(v) => updateMutation.mutate({ requireManualApproval: v })}
                  inheritNote={followingGlobalNote(settings?.requireManualApprovalDefault?.value ?? false)}
                  disabled={updateMutation.isPending}
                />
              )}

              {/* Served-feed GUID scheme (#598). Local feeds always serve their
                  own episode IDs; there's no publisher GUID to fall back to. */}
              {!isLocal && (
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTopSm}>Episode GUIDs</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <ToggleSwitch
                      checked={feed.ownEpisodeGuids === true}
                      onChange={(v) => updateMutation.mutate({ ownEpisodeGuids: v })}
                      disabled={updateMutation.isPending}
                      ariaLabel="Serve MinusPod episode IDs"
                    />
                    <span>Serve MinusPod episode IDs</span>
                  </label>
                  <p className="text-xs text-warning">
                    Uses MinusPod episode IDs as RSS GUIDs. Switching on an existing feed
                    makes subscribed apps treat every episode as new once.
                  </p>
                </div>
              </div>
              )}

              {audiobookshelf?.enabled === true && (
                <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                  <span className={rowLabelTopSm}>Audiobookshelf</span>
                  <div className="flex flex-col gap-1 flex-1 min-w-0">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <ToggleSwitch
                        checked={feed.audiobookshelfSyncExcluded === true}
                        onChange={(v) => updateMutation.mutate({ audiobookshelfSyncExcluded: v })}
                        disabled={updateMutation.isPending}
                        ariaLabel="Exclude from sync"
                      />
                      <span>Exclude from sync</span>
                    </label>
                  </div>
                </div>
              )}

              {/* Per-feed run log storage override */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Run logs</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.episodeLogs ?? ''}
                    onChange={(e) => updateMutation.mutate({
                      episodeLogs: e.target.value === ''
                        ? null : (e.target.value as EpisodeLogsOverride),
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start w-full sm:w-auto min-w-0 max-w-full ${selectBase}`}
                    aria-label="Run log storage"
                  >
                    <option value="">{inheritLabel('Use global', settingsReady ? globalEpisodeLogsLabel : undefined)}</option>
                    <option value="on">Keep logs</option>
                    <option value="off">Don't keep logs</option>
                  </select>
                  <p className="text-xs text-muted-foreground">
                    Keeps each run's pipeline log, readable on the episode page.
                    Nothing is kept while global retention is 0 days.
                  </p>
                </div>
              </div>

              {/* Per-feed storage retention override. Three states share one
                  control: inherit, archive (0), and an explicit day count, so
                  the number field only appears once "Keep for" is chosen. */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Retention</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <select
                      value={retentionMode}
                      onChange={(e) => {
                        const mode = e.target.value as RetentionMode;
                        if (mode === 'global') updateMutation.mutate({ retentionDaysOverride: null });
                        else if (mode === 'archive') updateMutation.mutate({ retentionDaysOverride: 0 });
                        // Seeding from the global window would send 0 (= archive,
                        // silently) whenever global retention is disabled.
                        else updateMutation.mutate({
                          retentionDaysOverride: globalStorageRetentionDays > 0
                            ? globalStorageRetentionDays : 30,
                        });
                      }}
                      disabled={updateMutation.isPending}
                      className={`self-start w-full sm:w-auto min-w-0 max-w-full ${selectBase}`}
                      aria-label="Retention"
                    >
                      <option value="global">{inheritLabel('Use global', settingsReady ? globalStorageRetentionLabel : undefined)}</option>
                      <option value="archive">Archive, never delete</option>
                      <option value="custom">Keep for</option>
                    </select>
                    {retentionMode === 'custom' && (
                      <>
                        <DraftNumberInput
                          value={feed.retentionDaysOverride != null && feed.retentionDaysOverride > 0
                            ? feed.retentionDaysOverride : null}
                          fallback={null}
                          min={1}
                          max={MAX_RETENTION_DAYS}
                          step={1}
                          parse={parseOptionalNumber}
                          onChange={(v) => retentionDaysField.setValue(v != null ? String(v) : '')}
                          onBlur={() => commitFloat(
                            retentionDaysField, feed.retentionDaysOverride,
                            'retentionDaysOverride', 1, MAX_RETENTION_DAYS)}
                          className="w-24"
                          ariaLabel="Retention days"
                        />
                        <span className="text-xs text-muted-foreground">days</span>
                      </>
                    )}
                    {feed.retentionDaysOverride === 0 && (
                      <span className={`${badgeBase} ${tint.blue}`}>
                        Archived
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    How long processed audio stays on disk. Archive keeps it forever, even
                    through Clear all processed audio.
                  </p>
                </div>
              </div>

              {/* Per-feed pre-cut original audio override */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Original audio</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <select
                      value={feed.keepOriginalAudioOverride == null
                        ? '' : feed.keepOriginalAudioOverride ? 'on' : 'off'}
                      onChange={(e) => updateMutation.mutate({
                        keepOriginalAudioOverride: e.target.value === ''
                          ? null : e.target.value === 'on',
                      })}
                      disabled={updateMutation.isPending}
                      className={`self-start w-full sm:w-auto min-w-0 max-w-full ${selectBase}`}
                      aria-label="Keep original audio"
                    >
                      <option value="">{inheritLabel('Use global', audioReady ? globalKeepOriginalLabel : undefined)}</option>
                      <option value="on">Keep the uncut copy</option>
                      <option value="off">Discard the uncut copy</option>
                    </select>
                    {feed.keepOriginalAudioOverride != null && (
                      <span className={`${badgeBase} ${tint.blue}`}>
                        Override: {feed.keepOriginalAudioOverride ? 'keeping' : 'discarding'}
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    Review mode in the ad editor plays the uncut copy. Discarding it roughly
                    halves storage, from the next episode.
                  </p>
                </div>
              </div>
            </div>
          </CollapsibleSection>

          {/* Segment actions (issue #565): per-feed remove/beep/keep/mark overrides,
              show-segment detection, and the bulk re-render trigger. */}
          <CollapsibleSection
            variant="subsection"
            title="Segment actions"
            subtitle="Per-feed overrides, show-segment detection, and re-rendering already-processed episodes"
            defaultOpen={false}
            storageKey={`feed-segment-actions-${slug}`}
          >
            <div className="flex flex-col gap-3 pt-1">
              <p className="text-sm text-muted-foreground">
                Remove cuts a segment, Beep replaces it with a tone, Keep leaves it, Mark leaves it and adds a skippable chapter.
              </p>
              <div className="space-y-2">
                {SEGMENT_CATEGORIES.map((category) => {
                  const override = segmentOverrides[category];
                  const globalValue = settings?.segmentCategoryActions?.value?.[category] ?? DEFAULT_SEGMENT_ACTION;
                  const globalActionLabel = settingsReady ? SEGMENT_ACTION_LABELS[globalValue] : undefined;
                  return (
                    <SegmentInheritRow
                      key={category}
                      label={SEGMENT_CATEGORY_LABELS[category]}
                      description={SEGMENT_CATEGORY_DESCRIPTIONS[category]}
                      followingLabel={override === undefined ? globalActionLabel : undefined}
                    >
                      <SegmentActionToggle
                        value={override ?? 'inherit'}
                        inherit={{
                          label: (
                            <>
                              Inherit
                              {globalActionLabel && <span className="hidden sm:inline"> ({globalActionLabel})</span>}
                            </>
                          ),
                          ariaLabel: inheritLabel('Inherit global', globalActionLabel),
                        }}
                        disabled={updateMutation.isPending}
                        ariaLabel={`${SEGMENT_CATEGORY_LABELS[category]} action`}
                        onChange={(choice: SegmentAction | 'inherit') => {
                          if (choice === 'inherit') {
                            if (override !== undefined) clearSegmentActionOverride(category);
                          } else {
                            setSegmentActionOverride(category, choice);
                          }
                        }}
                      />
                    </SegmentInheritRow>
                  );
                })}
              </div>
              <div className="pt-2 border-t border-border">
                <h4 className={subHeading}>Overrides</h4>
                <p className="mt-1 text-sm text-muted-foreground">
                  Apply only when a segment's category is set to Keep or Mark. Category leaves the category's action.
                </p>
                <div className="mt-2 space-y-2">
                  {SEGMENT_OVERRIDE_KEYS.map((key) => {
                    const override = overrideRowOverrides[key];
                    const globalValue = settings?.segmentOverrideActions?.value?.[key] ?? DEFAULT_SEGMENT_OVERRIDE_ACTIONS[key];
                    const globalLabel = settingsReady ? SEGMENT_OVERRIDE_ACTION_LABELS[globalValue] : undefined;
                    return (
                      <SegmentInheritRow
                        key={key}
                        label={SEGMENT_OVERRIDE_LABELS[key]}
                        description={SEGMENT_OVERRIDE_DESCRIPTIONS[key]}
                        followingLabel={override === undefined ? globalLabel : undefined}
                      >
                        <SegmentActionToggle<SegmentOverrideAction>
                          actions={SEGMENT_OVERRIDE_ACTIONS}
                          labels={SEGMENT_OVERRIDE_ACTION_LABELS}
                          ariaLabels={SEGMENT_OVERRIDE_ACTION_ARIA_LABELS}
                          inheritGrid
                          value={override ?? 'inherit'}
                          inherit={{
                            label: (
                              <>
                                Inherit
                                {globalLabel && <span className="hidden sm:inline"> ({globalLabel})</span>}
                              </>
                            ),
                            ariaLabel: inheritLabel('Inherit global', globalLabel),
                          }}
                          disabled={updateMutation.isPending}
                          ariaLabel={`${SEGMENT_OVERRIDE_LABELS[key]} action`}
                          onChange={(choice: SegmentOverrideAction | 'inherit') => updateOverrideRow(key, choice)}
                        />
                      </SegmentInheritRow>
                    );
                  })}
                </div>
              </div>
              {segmentActionError && <p className="text-xs text-destructive">{segmentActionError}</p>}

              {/* Show-segment detection (issue #565): inherits the global detectShowSegments default. */}
              <TriStateRow
                divided
                label="Show segments"
                description="Finds the show's intro, outro and credits, and preview bumpers so you can keep or cut them by category. Rough edges where music dominates."
                ariaLabel="Show segments"
                value={feed.detectShowSegments}
                onChange={(v) => updateMutation.mutate({ detectShowSegments: v })}
                inheritNote={followingGlobalNote(settings?.detectShowSegments?.value ?? false)}
                disabled={updateMutation.isPending}
              />

              {/* Short host asks: inherits the global snipShortAsks default. */}
              <TriStateRow
                divided
                label="Short host asks"
                description="Finds short host asks (subscribe, rate, own promotion, sponsor thank-yous; 2-40 s). Each follows its category's action."
                ariaLabel="Detect short host asks and sponsor thanks"
                value={feed.snipShortAsks}
                onChange={(v) => updateMutation.mutate({ snipShortAsks: v })}
                inheritNote={followingGlobalNote(settings?.snipShortAsks?.value ?? false)}
                disabled={updateMutation.isPending}
              />

              {/* Bulk re-render (issue #565): apply the current segment
                  actions to every already-processed episode. */}
              <div className="pt-2 border-t border-border flex flex-col gap-2">
                <button
                  type="button"
                  onClick={handleRerenderClick}
                  disabled={rerenderMutation.isPending}
                  className={`self-start ${btnBase} ${btnSecondary}`}
                >
                  {rerenderMutation.isPending ? 'Re-rendering...' : 'Re-render episodes'}
                </button>
                <p className="text-xs text-muted-foreground">
                  Applies the current segment actions to every processed episode with a retained original.
                </p>
                {rerenderResult && (
                  <p className="text-xs text-muted-foreground">
                    {rerenderResult.queued} episode{rerenderResult.queued === 1 ? '' : 's'} queued, {rerenderResult.skipped} skipped.
                  </p>
                )}
                {rerenderError && !confirmRerender && <p role="alert" className="text-xs text-destructive">{rerenderError}</p>}
              </div>
            </div>
          </CollapsibleSection>

          {/* Cue tuning overrides (collapsible, advanced knobs) */}
          <CollapsibleSection
            variant="subsection"
            title="Cue tuning overrides"
            defaultOpen={false}
            storageKey={`feed-cue-tuning-${slug}`}
          >
            <div className="flex flex-col gap-3 pt-1">
              {/* Cue match threshold */}
              <CueOverrideRow label="Cue threshold" min={CUE_SCORE_MIN} max={CUE_SCORE_MAX} step={0.01}
                value={cueScoreField.value} setValue={cueScoreField.setValue} feedValue={feed.cueTemplateScoreOverride}
                hint="Empty = use global" formatOverride={(v) => v.toFixed(2)}
                placeholder={
                  settings?.audioCueTemplateScore?.value != null
                    ? String(settings.audioCueTemplateScore.value)
                    : '0.75'
                }
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(cueScoreField, feed.cueTemplateScoreOverride,
                  'cueTemplateScoreOverride', CUE_SCORE_MIN, CUE_SCORE_MAX)} />

              {/* create-from-pairs tri-state. The badge trails the hint so the
                  select stays first in the column, sharing the left edge every
                  other control in this section uses. */}
              <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 text-sm">
                <label htmlFor={`feed-cue-pairs-${slug}`} className="text-muted-foreground sm:w-32 shrink-0">Create ads from cue pairs</label>
                <div className="flex items-center gap-2 flex-wrap">
                  <TriStateSelect
                    id={`feed-cue-pairs-${slug}`}
                    ariaLabel="Create ads from cue pairs"
                    value={feed.cueCreateFromPairsOverride}
                    onChange={(next) => updateMutation.mutate({ cueCreateFromPairsOverride: next })}
                    disabled={updateMutation.isPending}
                    className={`flex-1 sm:flex-none min-w-0 ${selectBase}`}
                  />
                  <span className="text-xs text-muted-foreground">Empty = use global</span>
                  <ExperimentalBadge />
                  {feed.cueCreateFromPairsOverride != null && (
                    <span className={`${badgeBase} ${tint.blue}`}>
                      Override: {feed.cueCreateFromPairsOverride ? 'on' : 'off'}
                    </span>
                  )}
                </div>
              </div>

              <div className="flex flex-col sm:flex-row sm:items-center gap-2 sm:gap-3 text-sm">
                <label htmlFor={`feed-cue-cut-${slug}`} className="text-muted-foreground sm:w-32 shrink-0">Cut matched cue audio</label>
                <div className="flex items-center gap-2 flex-wrap">
                  <TriStateSelect
                    id={`feed-cue-cut-${slug}`}
                    ariaLabel="Cut matched cue audio"
                    value={feed.cueCutMatchesOverride}
                    onChange={(next) => updateMutation.mutate({ cueCutMatchesOverride: next })}
                    disabled={updateMutation.isPending}
                    className={`flex-1 sm:flex-none min-w-36 ${selectBase}`}
                  />
                  <span className="text-xs text-muted-foreground">Empty = use global</span>
                  {feed.cueCutMatchesOverride != null && (
                    <span className={`${badgeBase} ${tint.blue}`}>
                      Override: {feed.cueCutMatchesOverride ? 'on' : 'off'}
                    </span>
                  )}
                </div>
              </div>

              <CueOverrideRow label="Pair min break" min={1} max={600} step={1}
                value={pairMinField.value} setValue={pairMinField.setValue} feedValue={feed.cuePairMinBreakOverride}
                hint="s, empty = global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(pairMinField, feed.cuePairMinBreakOverride,
                  'cuePairMinBreakOverride', 1, 600)} />
              <CueOverrideRow label="Pair max break" min={1} max={3600} step={1}
                value={pairMaxField.value} setValue={pairMaxField.setValue} feedValue={feed.cuePairMaxBreakOverride}
                hint="s, empty = global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(pairMaxField, feed.cuePairMaxBreakOverride,
                  'cuePairMaxBreakOverride', 1, 3600)} />
              <CueOverrideRow label="Pair max fraction" min={0} max={1} step={0.05}
                value={pairFracField.value} setValue={pairFracField.setValue} feedValue={feed.cuePairMaxBreakFractionOverride}
                hint="0-1, empty = global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(pairFracField, feed.cuePairMaxBreakFractionOverride,
                  'cuePairMaxBreakFractionOverride', 0, 1)} />
              <CueOverrideRow label="Snap confidence" min={0} max={1} step={0.01}
                value={snapConfField.value} setValue={snapConfField.setValue} feedValue={feed.cueSnapConfidenceOverride}
                hint="0-1, empty = global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(snapConfField, feed.cueSnapConfidenceOverride,
                  'cueSnapConfidenceOverride', 0, 1)} />
              <CueOverrideRow label="Snap lead" min={0.5} max={30} step={0.5}
                value={snapLeadField.value} setValue={snapLeadField.setValue} feedValue={feed.cueSnapLeadOverride}
                hint="s, empty = global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(snapLeadField, feed.cueSnapLeadOverride,
                  'cueSnapLeadOverride', 0.5, 30)} />
              <CueOverrideRow label="Snap lag" min={0.5} max={30} step={0.5}
                value={snapLagField.value} setValue={snapLagField.setValue} feedValue={feed.cueSnapLagOverride}
                hint="s, empty = global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(snapLagField, feed.cueSnapLagOverride,
                  'cueSnapLagOverride', 0.5, 30)} />
              <CueOverrideRow label="Block reach (seconds)" min={0} max={600} step={1}
                value={blockReachField.value} setValue={blockReachField.setValue} feedValue={feed.cueBlockReachOverride}
                hint={`${BLOCK_REACH_HELP} Empty uses the global value.`}
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(blockReachField, feed.cueBlockReachOverride,
                  'cueBlockReachOverride', 0, 600)} />
            </div>
          </CollapsibleSection>

          {/* Advanced settings (collapsible; rarely-changed knobs) */}
          <CollapsibleSection
            variant="subsection"
            title="Advanced"
            subtitle="Download requests, cut snapping, ad review holds, and differential checks"
            defaultOpen={false}
            storageKey={`feed-advanced-${slug}`}
          >
            <div className="flex flex-col gap-3 pt-1">
              <UserAgentOverrideField
                id={`download-ua-${slug}`}
                label="Download User-Agent"
                feed={feed}
                field="downloadUserAgentOverride"
                globalValue={settings?.downloadUserAgent?.value}
                hint="Audio, artwork, and chapters for this feed. Blank uses global. Cross-fetch uses a different client."
                saveAriaLabel="Save download User-Agent"
                useGlobalAriaLabel="Use global download User-Agent"
                errorFallback="Could not save the download User-Agent."
                disabled={updateMutation.isPending}
                onSave={(next, callbacks) => updateMutation.mutate({ downloadUserAgentOverride: next }, callbacks)}
              />
              <UserAgentOverrideField
                id={`feed-ua-${slug}`}
                label="RSS User-Agent"
                feed={feed}
                field="feedUserAgentOverride"
                globalValue={settings?.feedUserAgent?.value}
                hint="This feed's own RSS fetch. Blank uses global."
                saveAriaLabel="Save RSS User-Agent"
                useGlobalAriaLabel="Use global RSS User-Agent"
                errorFallback="Could not save the RSS User-Agent."
                disabled={updateMutation.isPending}
                onSave={(next, callbacks) => updateMutation.mutate({ feedUserAgentOverride: next }, callbacks)}
              />
              {/* Boundary-snap opt-ins (simple flags; off unless enabled here) */}
              {(
                [
                  {
                    label: 'Silence snap',
                    field: 'silenceSnapEnabled' as const,
                    ariaLabel: 'Snap cuts to silence',
                    toggleLabel: 'Snap cuts to silence',
                    warning: 'Moves cut edges to nearby silence; a bad match can clip speech.',
                  },
                  {
                    label: 'Transition snap',
                    field: 'transitionSnapEnabled' as const,
                    ariaLabel: 'Snap to content transitions',
                    toggleLabel: 'Snap to content transitions',
                    warning: 'Snaps cut edges to transition cues; verify results on this feed first.',
                  },
                ] satisfies Array<{
                  label: string;
                  field: keyof Pick<UpdateFeedPayload, 'silenceSnapEnabled' | 'transitionSnapEnabled'>;
                  ariaLabel: string;
                  toggleLabel: string;
                  warning: string;
                }>
              ).map(({ label, field, ariaLabel, toggleLabel, warning }) => (
                <div key={field} className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                  <span className={rowLabelTopSm}>{label}</span>
                  <div className="flex flex-col gap-1 flex-1 min-w-0">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <ToggleSwitch
                        checked={feed[field] === true}
                        onChange={(v) => updateMutation.mutate({ [field]: v })}
                        disabled={updateMutation.isPending}
                        ariaLabel={ariaLabel}
                      />
                      <span>{toggleLabel}</span>
                    </label>
                    <p className="text-xs text-warning">
                      {warning}
                    </p>
                  </div>
                </div>
              ))}

              <CueOverrideRow label="Ignore intro ads" min={0} max={600} step={10}
                value={introExclusionField.value} setValue={introExclusionField.setValue}
                feedValue={feed.adDetectionExcludeStartOverride}
                hint="s, empty = use global" placeholder="global"
                disabled={updateMutation.isPending}
                onBlur={() => {
                  const value = parseFloat(introExclusionField.value);
                  if (value > 0 && value < 1) {
                    introExclusionField.setValue(s(feed.adDetectionExcludeStartOverride));
                    return;
                  }
                  commitFloat(introExclusionField, feed.adDetectionExcludeStartOverride,
                    'adDetectionExcludeStartOverride', 0, 600);
                }}
                description="Markers beginning in this opening window are ignored. Set 0 to disable the global exclusion for this feed." />

              {/* Max ad duration override (Phase C held-for-review) */}
              <CueOverrideRow label="Max ad duration" min={1} max={3600} step={1}
                value={maxAdDurField.value} setValue={maxAdDurField.setValue} feedValue={feed.maxAdDurationOverride}
                hint="s, empty = no cap" placeholder="no cap"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(maxAdDurField, feed.maxAdDurationOverride,
                  'maxAdDurationOverride', 1, 3600)}
                description="Ads longer than this are held for review instead of cut. Also raises the longest single LLM detection. Applies on the next reprocess." />

              {/* Length past which an ad needs a confirmed sponsor */}
              <CueOverrideRow label="Sponsor needed over" min={30} max={3600} step={1}
                value={maxAdDurRejectField.value} setValue={maxAdDurRejectField.setValue}
                feedValue={feed.maxAdDurationRejectOverride}
                hint="s, empty = use global" placeholder="global"
                disabled={updateMutation.isPending}
                onBlur={() => commitFloat(maxAdDurRejectField, feed.maxAdDurationRejectOverride,
                  'maxAdDurationRejectOverride', 30, 3600)}
                description="Ads longer than this need a confirmed sponsor. Also raises the longest single LLM detection; set it to the show's longest ad block." />

              {/* Hold for review: inherits the global holdForReview default. */}
              <TriStateRow
                label="Hold uncertain detections"
                description="On: uncertain detections wait in Ad review and stay in the audio until you approve them. Off: they are left in and listed as Not cut."
                ariaLabel="Hold uncertain detections for review"
                value={feed.holdForReview}
                onChange={(v) => updateMutation.mutate({ holdForReview: v })}
                inheritNote={followingGlobalNote(settings?.holdForReview?.value ?? settings?.defaults?.holdForReview ?? false)}
                disabled={updateMutation.isPending}
              />

              {/* Splice-veto override. Tri-state so a feed can also be held
                  to the check when the global is off. */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Splice check</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.spliceVetoEnabled === null || feed.spliceVetoEnabled === undefined
                      ? '' : String(feed.spliceVetoEnabled)}
                    onChange={(e) => updateMutation.mutate({
                      spliceVetoEnabled: e.target.value === ''
                        ? null : e.target.value === 'true',
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Splice check"
                  >
                    <option value="">{inheritLabel('Use global', settingsReady ? (settings.spliceVetoEnabled?.value === false ? 'off' : 'on') : undefined)}</option>
                    <option value="true">Hold cuts without splice evidence</option>
                    <option value="false">Cut without splice evidence</option>
                  </select>
                  <p className="text-xs text-muted-foreground">
                    Long cuts are held unless the audio shows an edit point at their
                    edges. Turn off if correct ads keep being held.
                  </p>
                </div>
              </div>

              {/* Speech-free gaps next to ads: tri-state over the global vadGapCutSpeechlessAdjacent */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTop}>Speech-free gaps</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.vadGapCutSpeechlessOverride == null
                      ? '' : feed.vadGapCutSpeechlessOverride ? 'cut' : 'keep'}
                    onChange={(e) => updateMutation.mutate({
                      vadGapCutSpeechlessOverride: e.target.value === '' ? null : e.target.value === 'cut',
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start w-full sm:w-auto min-w-0 max-w-full disabled:opacity-50 ${selectBase}`}
                    aria-label="Cut speech-free gaps next to ads"
                  >
                    <option value="">{inheritLabel('Use global setting', settingsReady ? (settings.vadGapCutSpeechlessAdjacent?.value ? 'cut' : 'keep') : undefined)}</option>
                    <option value="cut">Cut</option>
                    <option value="keep">Keep</option>
                  </select>
                  <p className="text-xs text-muted-foreground">
                    When a stretch with no speech, usually music, touches an ad, Cut removes it with the ad and Keep leaves it in.
                  </p>
                </div>
              </div>

              {/* Cue-gated approval (Phase C held-for-review) */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTopSm}>Cue gating</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <label className="flex items-center gap-2 cursor-pointer">
                    <ToggleSwitch
                      checked={feed.cueGatedApproval === true}
                      onChange={(v) => updateMutation.mutate({ cueGatedApproval: v })}
                      disabled={updateMutation.isPending}
                      ariaLabel="Only cue-backed ads auto-cut"
                    />
                    <span>Only cue-backed ads auto-cut</span>
                  </label>
                  <p className="text-xs text-warning">
                    Only ads with audio cue evidence auto-cut; others are held for review. Enable cue templates first.
                  </p>
                </div>
              </div>

              {/* Per-feed verification mode (#599). */}
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTopSm}>Verification</span>
                <LlmGate disabled={llmDisabled} id="feed-verification" className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={cueOnlyActive ? 'skip' : feed.skipSecondPass == null ? 'inherit' : feed.skipSecondPass ? 'skip' : 'run'}
                    onChange={(e) => updateMutation.mutate({
                      skipSecondPass: e.target.value === 'inherit' ? null : e.target.value === 'skip',
                    })}
                    disabled={updateMutation.isPending || cueOnlyActive}
                    className={`self-start min-w-0 disabled:opacity-50 ${selectBase}`}
                    aria-label="Verification pass"
                  >
                    <option value="inherit">{inheritLabel('Inherit global', settingsReady ? (settings.skipSecondPass?.value ? 'Skip' : 'Run') : undefined)}</option>
                    <option value="run">Run verification</option>
                    <option value="skip">Skip verification</option>
                  </select>
                  {cueOnlyActive ? (
                    <p className="text-xs text-muted-foreground">
                      Verification is skipped in cue-only mode.
                    </p>
                  ) : (
                    <p className="text-xs text-muted-foreground">
                      Verification scans the processed audio a second time. Skipping it reduces LLM use.
                    </p>
                  )}
                </LlmGate>
              </div>

              {/* Cross-fetch differential (Layer 3): auto for DAI-looking feeds,
                  with explicit per-feed on/off overrides. Local feeds have no
                  upstream audio URL to fetch twice. */}
              {!isLocal && (
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTopSm}>Cross-fetch diff</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <select
                      value={feed.differentialFetchMode ?? 'inherit'}
                      onChange={(e) => {
                        const v = e.target.value;
                        updateMutation.mutate({ differentialFetchMode: v as 'inherit' | 'auto' | 'on' | 'off' });
                      }}
                      disabled={updateMutation.isPending}
                      className={`min-w-0 disabled:opacity-50 ${selectBase}`}
                      aria-label="Fetch each episode twice to find inserted ads"
                    >
                      <option value="inherit">{inheritLabel('Inherit global', settingsReady ? (settings.differentialFetchMode?.value ?? 'auto') : undefined)}</option>
                      <option value="auto">Auto (on for dynamic-ad feeds)</option>
                      <option value="on">On</option>
                      <option value="off">Off</option>
                    </select>
                    <span
                      className={`${badgeBase} ${
                        feed.differentialFetchEffective
                          ? tint.destructive
                          : tint.secondary
                      }`}
                      title={feed.differentialFetchEffective
                        ? 'Based on this feed\'s recent episodes, new episodes are fetched twice and compared. Each episode\'s own audio URL makes the final call.'
                        : 'Based on this feed\'s recent episodes, new episodes are fetched once. Each episode\'s own audio URL makes the final call.'}
                    >
                      {feed.differentialFetchEffective ? 'Runs on this feed' : 'Not running'}
                    </span>
                    {feed.daiLikely && (
                      <span
                        className={`${badgeBase} ${tint.destructive}`}
                        title="This feed's audio URLs route through a known dynamic ad insertion service."
                      >
                        DAI likely
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-warning">
                    Downloads each new episode twice and compares them; audio that differs was
                    inserted dynamically. Doubles this feed's download count.
                  </p>
                </div>
              </div>
              )}

              {/* Local feeds have no publisher transcript to compare against. */}
              {!isLocal && (
              <div className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm">
                <span className={rowLabelTopSm}>Transcript diff</span>
                <div className="flex flex-col gap-1 flex-1 min-w-0">
                  <select
                    value={feed.transcriptDifferential == null ? 'inherit' : feed.transcriptDifferential ? 'on' : 'off'}
                    onChange={(e) => updateMutation.mutate({
                      transcriptDifferential: e.target.value === 'inherit' ? null : e.target.value === 'on',
                    })}
                    disabled={updateMutation.isPending}
                    className={`self-start min-w-0 disabled:opacity-50 ${selectBase}`}
                    aria-label="Compare with the publisher transcript"
                  >
                    <option value="inherit">{inheritLabel('Inherit global', settingsReady ? (settings.transcriptDifferentialEnabled?.value === false ? 'Off' : 'On') : undefined)}</option>
                    <option value="on">On</option>
                    <option value="off">Off</option>
                  </select>
                  <p className="text-xs text-muted-foreground">
                    Flags speech missing from the publisher's linked transcript as a likely ad.
                    Gaps no other stage confirms are held for review.
                  </p>
                </div>
              </div>
              )}
            </div>
          </CollapsibleSection>
          </SearchableSectionGroup>
        </div>
      </TabPanelCard>
      {confirmRerender && (
        <ConfirmModal
          title="Re-render processed episodes?"
          confirmLabel="Re-render"
          busyLabel="Starting..."
          destructive={false}
          pending={rerenderMutation.isPending}
          onCancel={() => { setRerenderError(null); setConfirmRerender(false); }}
          onConfirm={() => rerenderMutation.mutate(undefined, { onSuccess: () => setConfirmRerender(false) })}
        >
          <p>Re-renders this feed's processed episodes with the current segment actions. Episodes without a retained original are skipped.</p>
          {rerenderError && <p role="alert" className="text-destructive">{rerenderError}</p>}
        </ConfirmModal>
      )}
    </div>
  );
}

export default FeedSettingsPanel;
