import { useState, useEffect, useLayoutEffect, useCallback, useMemo, useRef, type ReactNode } from 'react';
import { BookOpen, FileText } from 'lucide-react';
import QueryError from '../components/QueryError';
import { useUnsavedChanges } from '../hooks/useUnsavedChanges';
import { useSyncFromQuery } from '../hooks/useSyncFromQuery';
import { useLocation } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { getSettings, updateSettings, resetSettings, resetPrompts, resetPrompt, getWhisperModels, getSystemStatus, runCleanup, getRetention, updateRetention, getProcessingTimeouts, updateProcessingTimeouts, getAudioSettings, updateAudioSettings, testReviewerAudio } from '../api/settings';
import type { PromptName, UpdateSettingsResult } from '../api/settings';
import { useModelCatalog } from '../hooks/useModelCatalog';
import { useModelsRefresh } from '../hooks/useModelsRefresh';
import { getReviewerSettings, updateReviewerSettings } from '../api/community';
import { getErrorMessage } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { SkeletonRows } from '../components/Skeleton';
import type { AffectedRunsAction, BadgePosition, EpisodeLogLevel, LowAdYieldAction, LlmProvider, ModelPricingOverride, ProviderSlot, ReprocessCorrectionsPolicy, SystemStatus, WhisperBackend, WhisperApiConfig, UpdateSettingsPayload, Settings as SettingsShape } from '../api/types';
import { AUTO_PROCESS_WINDOW, FEED_ADD_BACKFILL, LLM_PROVIDERS, LLM_PROVIDER_LABELS, SAME_AS_PASS, SLOT_PRIMARY, SLOT_SECONDARY } from '../api/types';

import SystemStatusSection from './settings/SystemStatusSection';
import StorageRetentionSection from './settings/StorageRetentionSection';
import DataManagementSection from './settings/DataManagementSection';
import TroubleshootingSection from './settings/TroubleshootingSection';
import DatabaseStatsSection from './settings/DatabaseStatsSection';
import NotificationsSection from './settings/NotificationsSection';
import AuthenticatedFeedsSection from './settings/AuthenticatedFeedsSection';
import CulvertSection from './settings/CulvertSection';
import SecuritySection from './settings/SecuritySection';
import DeviceManagementSection from './settings/DeviceManagementSection';
import ConfirmResetButton from './settings/ConfirmResetButton';
import AppearanceSection from './settings/AppearanceSection';
import DateTimeSection from './settings/DateTimeSection';
import PodcastIndexSection from './settings/PodcastIndexSection';
import YouTubeSection from './settings/YouTubeSection';
import GpodderSyncSection from './settings/GpodderSyncSection';
import AudiobookshelfSyncSection from './settings/AudiobookshelfSyncSection';
import { useDebouncedValue } from '../hooks/useDebouncedValue';
import LLMProviderSection from './settings/LLMProviderSection';
import { ACCOUNT_PREFLIGHT_DEBOUNCE_MS, accountChangeNote, affectedRunsKey, cancelRunIds } from './settings/accountSwitch';
import {
  listProviders,
  updateProvider,
  clearProvider,
  testProvider,
  testWhisperConnection,
  testLlmConnection,
  testSecondaryProviderConnection,
  testPodcastIndex,
  type AffectedRuns,
  type PendingAccountChange,
  type ProviderName,
  type ProvidersResponse,
} from '../api/providers';
import AIModelsSection from './settings/AIModelsSection';
import FailoverSection from './settings/FailoverSection';
import { backendAvailability } from './settings/WhisperBackendOptions';
import { cancelFailover, failoverQueryKey, getFailover, probeFailover, triggerFailover, type FailoverTargetName } from '../api/failover';
import { sectionVisible, useCollapsibleOpen } from '../components/CollapsibleSection';
import { DemoDisabled } from '../components/DemoDisabled';

const FAILOVER_STORAGE_KEY = 'settings-section-failover';
// Fields saved with a failover key or its headers so the secret and its destination never split.
const FAILOVER_LLM_DESTINATION: Array<keyof UpdateSettingsPayload> = ['failoverLlmProvider', 'failoverLlmBaseUrl'];
const FAILOVER_WHISPER_DESTINATION: Array<keyof UpdateSettingsPayload> = ['failoverWhisperApiBaseUrl'];
import StageTunablesSection from './settings/StageTunablesSection';
import SystemOneTunablesSection from './settings/SystemOneTunablesSection';
import { effectiveReviewModels, effectiveStageModel, hasAllSystemOneProfiles, isSystemOneRoute, systemOneRouteLabel } from './settings/systemoneWarnings';
import TranscriptionSection from './settings/TranscriptionSection';
import AudioSection from './settings/AudioSection';
import StreamingSettingsSection from './settings/StreamingSettingsSection';
import CoverArtSection from './settings/CoverArtSection';
import { feedsQueryOptions, refreshAllArtwork } from '../api/feeds';
import { activePricingModelIds, verificationPricingEnabled } from './settings/modelPricing';
import AdDetectionSection from './settings/AdDetectionSection';
import TranscriptNormalizationSection from './settings/TranscriptNormalizationSection';
import SeedSponsorsSection from './settings/SeedSponsorsSection';
import GlobalDefaultsSection from './settings/GlobalDefaultsSection';
import SegmentActionsSection from './settings/SegmentActionsSection';
import Podcasting20Section from './settings/Podcasting20Section';
import PromptsSection from './settings/PromptsSection';
import ExperimentsSection from './settings/ExperimentsSection';
import AdReviewerSection from './settings/AdReviewerSection';
import AudioCueDetectionSection from './settings/AudioCueDetectionSection';
import AudioFingerprintingSection, { FINGERPRINT_FALLBACK_LIMITS, fingerprintLimits } from './settings/AudioFingerprintingSection';
import PositionalPriorSection from './settings/PositionalPriorSection';
import PatternCleanupSection from './settings/PatternCleanupSection';
import CommunityPatternsSection from './settings/CommunityPatternsSection';
import DatabaseBackupSection from './settings/DatabaseBackupSection';
import OutboundRequestsSection from './settings/OutboundRequestsSection';
import SearchableSectionGroup from '../components/SearchableSectionGroup';
import { useSettingsSearch } from '../context/SettingsSearchContext';
import { SettingsSectionTargetContext } from '../context/SettingsSectionTargetContext';
import { describeReviewRoute, reconcileStageSlotsForSecondaryToggle } from './settings/settingsUtils';
import { btnLg, btnPrimary, touchTarget } from '../components/buttonStyles';
import { focusRing } from '../components/fieldStyles';
import { limitsOf } from '../utils/settingLimits';
import { pageHeader, pageTitle, pageDescription } from '../components/pageStyles';
import { apiUrl, uiUrl } from '../urlPrefix';
import { IS_DEMO } from '../demo/flag';
import { isLlmEnabled } from '../hooks/useLlmEnabled';

// External doc links stay link-styled so they read as clickable; touchTarget keeps the phone hit box.
const docsLink = `${touchTarget} gap-1 text-sm text-primary hover:underline whitespace-nowrap ${focusRing}`;

export function systemStatusRefetchInterval(status?: SystemStatus): number {
  const check = status?.podping?.check;
  return check?.status === 'pending' || check?.status === 'running' ? 2_000 : 30_000;
}

function SettingsGroupHeader({ title }: { title: string }) {
  // During an active settings search the group labels are noise (sections are
  // filtered individually), so hide them and let the matching cards stand alone.
  if (useSettingsSearch() !== null) return null;
  return (
    <div className="pt-2 pb-1 first:pt-0">
      <h3 className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
        {title}
      </h3>
    </div>
  );
}

export type SettingsCategoryId = 'general' | 'ai' | 'detection' | 'output' | 'data' | 'device';

const SETTINGS_CATEGORIES: ReadonlyArray<{ id: SettingsCategoryId; label: string }> = [
  { id: 'general', label: 'General' },
  { id: 'ai', label: 'AI and transcription' },
  { id: 'detection', label: 'Detection' },
  { id: 'output', label: 'Output' },
  { id: 'data', label: 'Data and security' },
  { id: 'device', label: 'Device management' },
];

// Anchors that moved: the old link opens the new section.
const LEGACY_ANCHORS: Record<string, string> = { 'device-management': 'device-profiles' };

// Category panel that holds the element with this id, read from the rendered DOM.
function categoryOfAnchor(id: string): SettingsCategoryId | null {
  const panel = document.getElementById(id)?.closest<HTMLElement>('[data-settings-category]');
  const category = panel?.dataset.settingsCategory;
  return SETTINGS_CATEGORIES.some((c) => c.id === category) ? (category as SettingsCategoryId) : null;
}

// Section cards rendered per category panel (hidden panels and search-hidden cards included).
function countSectionsByCategory(root: ParentNode): Record<SettingsCategoryId, number> {
  const counts = { general: 0, ai: 0, detection: 0, output: 0, data: 0, device: 0 };
  root.querySelectorAll<HTMLElement>('[data-settings-category]').forEach((panel) => {
    const id = panel.dataset.settingsCategory as SettingsCategoryId;
    counts[id] = Array.from(panel.querySelectorAll('[data-search-key]'))
      .filter((card) => !card.parentElement?.closest('[data-search-key]')).length;
  });
  return counts;
}

function SettingsCategoryPanel({
  category,
  activeCategory,
  children,
}: {
  category: SettingsCategoryId;
  activeCategory: SettingsCategoryId;
  children: ReactNode;
}) {
  const isSearching = useSettingsSearch() !== null;
  return (
    <div
      data-settings-category={category}
      className={activeCategory === category || isSearching ? 'space-y-4' : 'hidden'}
    >
      {children}
    </div>
  );
}

// null covers the int-or-blank provider overrides (#806), where blank means
// "inherit the provider type's default" rather than an unset field.
type SettingScalar = string | number | boolean | null;

type StageKey = 'detection' | 'verification' | 'chapters' | 'review';

// One registry row per Save-bar field. Hydration, the changed-field diff and dirty detection all resolve the
// server value through fieldBaseline(), so their fallback chains cannot drift apart (the drift behind #234
// and #513: hydration and diff must use identical fallbacks).
interface FieldSpec {
  // Key into settings, settings.defaults, and the PUT payload (all match).
  key: keyof UpdateSettingsPayload;
  // 'str': empty string falls back to the default ( || ); 'val': only
  // null/undefined falls back ( ?? ) so false and 0 are meaningful values.
  kind: 'str' | 'val';
  // Current form value for this field.
  value: SettingScalar;
  // Look up settings.defaults[key] ahead of the literal.
  useDefault?: boolean;
  // Trailing fallback when the default is absent; str-kind rows without a
  // default fall back to ''.
  literal?: SettingScalar;
  // Hydration target: a flat state setter ((v: never) so any concrete
  // Dispatch<SetStateAction<...>> is assignable)...
  set?: (v: never) => void;
  // ...or a property patch collected into one of the nested state objects.
  obj?: 'reviewer' | 'audioCue' | 'fingerprint' | 'whisperApi' | 'failoverLlm' | 'failoverWhisper';
  prop?: string;
  preserveExplicitBlank?: boolean;
  // Set while the entry cannot be saved; Save focuses the first such field instead of saving.
  invalid?: boolean;
  focus?: () => void;
}

function fieldBaseline(settings: SettingsShape, f: FieldSpec): SettingScalar | undefined {
  const setting = (settings as unknown as Record<string, { value?: SettingScalar; isDefault?: boolean } | undefined>)[f.key];
  const sv = setting?.value;
  if (f.preserveExplicitBlank && setting?.isDefault === false && sv === '') return '';
  const dv = f.useDefault
    ? (settings.defaults as unknown as Record<string, SettingScalar | undefined>)[f.key]
    : undefined;
  const dflt = dv ?? f.literal ?? (f.kind === 'str' ? '' : undefined);
  return f.kind === 'str' ? (sv || dflt) : (sv ?? dflt);
}

function providerAccountIdentity(
  slot: ProviderSlot,
  providers: { primary: LlmProvider | ''; secondary: LlmProvider | '' },
  urls: { primary: string; secondary: string },
): string {
  const provider = slot === SLOT_SECONDARY ? providers.secondary : providers.primary;
  const baseUrl = provider === LLM_PROVIDERS.SYSTEMONE_COMPATIBLE
    ? (slot === SLOT_SECONDARY ? urls.secondary : urls.primary).trim()
    : provider === LLM_PROVIDERS.OLLAMA || provider === LLM_PROVIDERS.OPENAI_COMPATIBLE
    ? (slot === SLOT_SECONDARY ? urls.secondary : urls.primary).trim()
    : '';
  return `${slot}:${provider}:${baseUrl}`;
}

function Settings() {
  const apiDocsLink = IS_DEMO
    ? { href: uiUrl('/api-docs') }
    : { href: apiUrl('/docs'), target: '_blank', rel: 'noopener noreferrer' };
  const queryClient = useQueryClient();
  const location = useLocation();
  const { isPasswordSet, setupAccess, setupTokenSource, setupLogLocation, logout, refreshStatus } = useAuth();

  const [systemPrompt, setSystemPrompt] = useState('');
  const [verificationPrompt, setVerificationPrompt] = useState('');
  const [chapterPrompt, setChapterPrompt] = useState('');
  const [systemPromptOverride, setSystemPromptOverride] = useState('');
  const [verificationPromptOverride, setVerificationPromptOverride] = useState('');
  const [chapterPromptOverride, setChapterPromptOverride] = useState('');
  const [patternCleanupPrompt, setPatternCleanupPrompt] = useState('');
  // Form state holds no hardcoded defaults: every field is hydrated from loaded settings (or the backend's
  // `settings.defaults.*`) before the form renders (the page shows a loader while `settingsLoading`; hydration
  // runs in the render phase). These initializers are neutral placeholders that are never displayed.
  const [reviewer, setReviewer] = useState({
    enabled: false,
    provider: '',
    model: '',
    maxShift: 0,
    reviewPrompt: '',
    resurrectPrompt: '',
    reviewPromptOverride: '',
    resurrectPromptOverride: '',
    parallelAds: 0,
    audioEnabled: false,
    audioPadding: 30,
    calibrationOnChange: true,
    // From the separate /settings/reviewer endpoint (reviewerSettings query),
    // merged into this section so the page Save persists everything together.
    updatePatterns: true,
    minTrimThreshold: 20,
  });
  const [audioCue, setAudioCue] = useState({
    enabled: false,
    freqMinHz: 1500,
    freqMaxHz: 8000,
    prominenceDb: 9,
    minConfidence: 0.8,
    templateScore: 0.75,
    formantAttenDb: 0,
    createFromPairs: false,
    cutMatches: false,
    snapConfidence: 0.8,
    snapLeadSeconds: 10,
    snapLagSeconds: 4,
    blockReachSeconds: 0,
    captureMinSeconds: 0.2,
    captureMaxSeconds: 10,
    captureMaxIntroSeconds: 60,
    captureMaxOutroSeconds: 60,
    pairConfidence: 0.85,
    pairMinBreakSeconds: 30,
    pairMaxBreakSeconds: 480,
    pairMaxBreakFraction: 0.5,
    silenceSnapNoiseDb: -50,
    silenceSnapMinDurationSeconds: 0.3,
    silenceSnapMaxDistanceSeconds: 2,
  });
  const [fingerprint, setFingerprint] = useState({
    enabled: true,
    matchStrictness: FINGERPRINT_FALLBACK_LIMITS.matchStrictness.default,
    minCoverage: FINGERPRINT_FALLBACK_LIMITS.minCoverage.default,
    gapToleranceS: FINGERPRINT_FALLBACK_LIMITS.gapToleranceS.default,
    minAdLengthS: FINGERPRINT_FALLBACK_LIMITS.minAdLengthS.default,
  });
  // Settings keys whose entry cannot be saved, each with a callback that focuses its input.
  const [fieldIssues, setFieldIssues] = useState<Record<string, () => void>>({});
  const reportFieldIssue = useCallback((settingKey: string, focus: (() => void) | null) => {
    setFieldIssues((prev) => {
      if (focus === null) {
        if (!(settingKey in prev)) return prev;
        const rest = { ...prev };
        delete rest[settingKey];
        return rest;
      }
      return { ...prev, [settingKey]: focus };
    });
  }, []);
  const issueOf = (key: string): Pick<FieldSpec, 'invalid' | 'focus'> => ({ invalid: key in fieldIssues, focus: fieldIssues[key] });
  const [positionalPriorEnabled, setPositionalPriorEnabled] = useState(false);
  const [selectedModel, setSelectedModel] = useState('');
  const [verificationModel, setVerificationModel] = useState('');
  // Per-phase provider overrides; '' inherits (see AIModelsSection's
  // provider selects for the exact fallback per stage).
  const [detectionProvider, setDetectionProvider] = useState('');
  const [verificationProvider, setVerificationProvider] = useState('');
  const [whisperModel, setWhisperModel] = useState('');
  const [autoProcessEnabled, setAutoProcessEnabled] = useState(false);
  const [autoProcessMaxAgeHours, setAutoProcessMaxAgeHours] = useState<number>(AUTO_PROCESS_WINDOW.default);
  const [feedAddBackfillCount, setFeedAddBackfillCount] = useState<number>(FEED_ADD_BACKFILL.default);
  const [maxFeedEpisodes, setMaxFeedEpisodes] = useState(0);
  const [podpingEnabled, setPodpingEnabled] = useState(false);
  const [rssRefreshIntervalMinutes, setRssRefreshIntervalMinutes] = useState(15);
  const [adaptiveRefreshEnabled, setAdaptiveRefreshEnabled] = useState(true);
  const [adaptiveRefreshMaxMinutes, setAdaptiveRefreshMaxMinutes] = useState(60);
  const [dormantFeedDays, setDormantFeedDays] = useState(0);
  const [onlyExposeProcessedDefault, setOnlyExposeProcessedDefault] = useState(false);
  const [feedItunesBlock, setFeedItunesBlock] = useState(true);
  const [requireManualApprovalDefault, setRequireManualApprovalDefault] = useState(false);
  const [preciseCutEdges, setPreciseCutEdges] = useState(false);
  const [cutEdgePauseDropDb, setCutEdgePauseDropDb] = useState(15);
  const [cutEdgeCrossfadeMs, setCutEdgeCrossfadeMs] = useState(40);
  const [heldWidenSeconds, setHeldWidenSeconds] = useState(0);
  const [whatsNewOnUpgrade, setWhatsNewOnUpgrade] = useState(true);
  const [artworkWatermarkEnabled, setArtworkWatermarkEnabled] = useState(false);
  const [artworkBadgePosition, setArtworkBadgePosition] = useState<BadgePosition>('bottom-right');
  const [lowAdYieldAction, setLowAdYieldAction] = useState<LowAdYieldAction>('nothing');
  const [episodeLogRetentionDays, setEpisodeLogRetentionDays] = useState(30);
  const [episodeLogLevel, setEpisodeLogLevel] = useState<EpisodeLogLevel>('debug');
  const [audioBitrate, setAudioBitrate] = useState('');
  const [streamJitEnabled, setStreamJitEnabled] = useState(false);
  const [streamFollowupEnabled, setStreamFollowupEnabled] = useState(true);
  const [episodeStreamPlayerEnabled, setEpisodeStreamPlayerEnabled] = useState(false);
  const [streamFirstChunkSeconds, setStreamFirstChunkSeconds] = useState(0);
  const [streamBitrate, setStreamBitrate] = useState('');
  const [streamChunkSeconds, setStreamChunkSeconds] = useState(60);
  const [streamSlots, setStreamSlots] = useState(1);
  const [streamHoldsPerWorker, setStreamHoldsPerWorker] = useState(4);
  const [audioEncoderCompressionLevel, setAudioEncoderCompressionLevel] = useState('');
  const [audioReplacementSoundEnabled, setAudioReplacementSoundEnabled] = useState(true);
  const [audioMp3StreamCopyEnabled, setAudioMp3StreamCopyEnabled] = useState(false);
  const [audioNormalizeEnabled, setAudioNormalizeEnabled] = useState(false);
  const [audioNormalizeIntensity, setAudioNormalizeIntensity] = useState('normal');
  const [skipFlacCompression, setSkipFlacCompression] = useState(false);
  const [transcribeRawApiChunks, setTranscribeRawApiChunks] = useState(false);
  const [maxArtworkBytes, setMaxArtworkBytes] = useState(26214400);
  const [maxRssBytes, setMaxRssBytes] = useState(209715200);
  const [maxAudioDownloadMb, setMaxAudioDownloadMb] = useState(500);
  const [localUploadMaxMb, setLocalUploadMaxMb] = useState(1024);
  const [vttTranscriptsEnabled, setVttTranscriptsEnabled] = useState(false);
  const [chaptersEnabled, setChaptersEnabled] = useState(false);
  const [chaptersInNotes, setChaptersInNotes] = useState(false);
  const [reviewLinksInNotes, setReviewLinksInNotes] = useState(false);
  const [processingSummaryInNotes, setProcessingSummaryInNotes] = useState(false);
  const [usePublisherAssets, setUsePublisherAssets] = useState(false);
  const [adChaptersIncludeHeld, setAdChaptersIncludeHeld] = useState(false);
  const [adChapterTitleFormat, setAdChapterTitleFormat] = useState('Ad: {label}');
  const [adChapterHeldTitleFormat, setAdChapterHeldTitleFormat] = useState('Possible ad: {label}');
  const [adChapterResumeTitle, setAdChapterResumeTitle] = useState('Show');
  const [adChapterMinConfidence, setAdChapterMinConfidence] = useState(0.9);
  const [chaptersModel, setChaptersModel] = useState('');
  const [chaptersProvider, setChaptersProvider] = useState('');
  const [minCutConfidence, setMinCutConfidence] = useState(0);
  const [minContentBetweenAdsSeconds, setMinContentBetweenAdsSeconds] = useState(12);
  const [adDetectionExcludeStartSeconds, setAdDetectionExcludeStartSeconds] = useState(0);
  const [maxAdDurationSeconds, setMaxAdDurationSeconds] = useState(300);
  const [maxAdDurationConfirmedSeconds, setMaxAdDurationConfirmedSeconds] = useState(900);
  const [maxLlmWindowAdSeconds, setMaxLlmWindowAdSeconds] = useState(420);
  const [maxUncorroboratedCutShare, setMaxUncorroboratedCutShare] = useState(50);
  const [verificationMissHoldMinConfidence, setVerificationMissHoldMinConfidence] = useState(0.6);
  const [verificationMissAutocutMinConfidence, setVerificationMissAutocutMinConfidence] = useState(0);
  const [learningMinConfidence, setLearningMinConfidence] = useState(0.85);
  const [learningMinConfidenceLong, setLearningMinConfidenceLong] = useState(0.92);
  const [learningMinPatternDuration, setLearningMinPatternDuration] = useState(15);
  const [learningMaxPatternDuration, setLearningMaxPatternDuration] = useState(120);
  const [differentialMeasuredCorrMax, setDifferentialMeasuredCorrMax] = useState(0.6);
  const [differentialHoldMinSeconds, setDifferentialHoldMinSeconds] = useState(10);
  const [spliceVetoEnabled, setSpliceVetoEnabled] = useState(true);
  const [audioAnalysisEnabled, setAudioAnalysisEnabled] = useState(true);
  const [spliceEvidenceEnabled, setSpliceEvidenceEnabled] = useState(true);
  const [vadGapCutSpeechlessAdjacent, setVadGapCutSpeechlessAdjacent] = useState(false);
  const [transcriptDifferentialEnabled, setTranscriptDifferentialEnabled] = useState(true);
  // Neutral placeholder (cast); replaced by hydration before the form renders.
  const [llmProvider, setLlmProvider] = useState<LlmProvider>('' as LlmProvider);
  const [openaiBaseUrl, setOpenaiBaseUrl] = useState('');
  const [systemoneBaseUrl, setSystemoneBaseUrl] = useState('');
  // Optional second provider config; off by default (single-provider
  // installs never see these fields diverge from their neutral placeholders).
  const [secondaryProviderEnabled, setSecondaryProviderEnabled] = useState(false);
  // Always the saved value: a display-only fallback would differ from the
  // baseline hydration seeds from, leaving the form permanently dirty. The
  // type select shows a placeholder while this is unset.
  const [secondaryProvider, setSecondaryProvider] = useState<LlmProvider | ''>('');
  const [secondaryProviderBaseUrl, setSecondaryProviderBaseUrl] = useState('');
  // What happens to runs still bound to the old account when a slot's
  // endpoint or provider type changes. Requeue keeps the work.
  const [affectedRunsActions, setAffectedRunsActions] = useState<Record<ProviderSlot, AffectedRunsAction>>(
    { primary: 'requeue', secondary: 'requeue' });
  const [accountNote, setAccountNote] = useState<string | null>(null);
  const setAffectedRunsAction = useCallback(
    (slot: ProviderSlot, action: AffectedRunsAction) => setAffectedRunsActions((prev) => (
      prev[slot] === action ? prev : { ...prev, [slot]: action })),
    []);
  // True once the user edits or clears the secondary base URL, so an inline key
  // save can send an intentional clear ('') while a pre-hydration '' is skipped.
  const [secondaryBaseUrlDirty, setSecondaryBaseUrlDirty] = useState(false);
  // Manual per-provider request-rate limits (#747); 0 = unlimited.
  const [providerRequestsPerMin, setProviderRequestsPerMin] = useState(0);
  const [providerRequestsPerDay, setProviderRequestsPerDay] = useState(0);
  const [providerRequestsPerDayResetTimezone, setProviderRequestsPerDayResetTimezone] = useState('UTC');
  const [secondaryProviderRequestsPerMin, setSecondaryProviderRequestsPerMin] = useState(0);
  const [secondaryProviderRequestsPerDay, setSecondaryProviderRequestsPerDay] = useState(0);
  const [secondaryProviderRequestsPerDayResetTimezone, setSecondaryProviderRequestsPerDayResetTimezone] = useState('UTC');
  const [providerTokensPerMin, setProviderTokensPerMin] = useState(0);
  const [secondaryProviderTokensPerMin, setSecondaryProviderTokensPerMin] = useState(0);
  // Per-provider timeout/retries overrides (#806); null inherits the
  // provider type's default (see providerDefaults() in LLMProviderSection).
  const [providerATimeoutSeconds, setProviderATimeoutSeconds] = useState<number | null>(null);
  const [providerAMaxRetries, setProviderAMaxRetries] = useState<number | null>(null);
  const [providerBTimeoutSeconds, setProviderBTimeoutSeconds] = useState<number | null>(null);
  const [providerBMaxRetries, setProviderBMaxRetries] = useState<number | null>(null);
  const [pricingSourceMode, setPricingSourceMode] = useState('auto');
  // Provider failover (#806); the API keys save separately, like Provider B's.
  const [failoverLlm, setFailoverLlm] = useState({
    enabled: false,
    provider: '' as LlmProvider | '',
    baseUrl: '',
    timeoutSeconds: null as number | null,
    maxRetries: null as number | null,
    detectionModel: '',
    reviewModel: '',
    verificationModel: '',
    chaptersModel: '',
  });
  const [failoverWhisper, setFailoverWhisper] = useState({
    enabled: false,
    backend: '' as WhisperBackend,
    model: '',
    apiBaseUrl: '',
    apiModel: '',
    apiTimeoutSeconds: 600,
    maxAttempts: null as number | null,
    language: '',
  });
  const [failoverProbeIntervalMinutes, setFailoverProbeIntervalMinutes] = useState(5);
  const [failoverRecoveryProbes, setFailoverRecoveryProbes] = useState(3);
  const [whisperBackend, setWhisperBackend] = useState<WhisperBackend>('' as WhisperBackend);
  const [whisperApiConfig, setWhisperApiConfig] = useState<WhisperApiConfig>({
    baseUrl: '', model: '',
  });
  const [whisperLanguage, setWhisperLanguage] = useState('');
  const [whisperComputeType, setWhisperComputeType] = useState('');
  const [whisperDevice, setWhisperDevice] = useState('');
  const [localModelIdleUnloadSeconds, setLocalModelIdleUnloadSeconds] = useState(1800);
  const [transcribeMaxChunkSeconds, setTranscribeMaxChunkSeconds] = useState(600);
  const [transcribeConcurrentChunks, setTranscribeConcurrentChunks] = useState(4);
  const [transcribeChunkOverlapSeconds, setTranscribeChunkOverlapSeconds] = useState(30);
  const [parakeetCpuWorkers, setParakeetCpuWorkers] = useState(1);
  const [parakeetQuantization, setParakeetQuantization] = useState('auto');
  const [gpuTranscribeMaxConcurrent, setGpuTranscribeMaxConcurrent] = useState(1);
  const [whisperCpuThreads, setWhisperCpuThreads] = useState(0);
  const [tailRetranscribeMinSeconds, setTailRetranscribeMinSeconds] = useState(10);
  const [tailRetranscribeMaxSeconds, setTailRetranscribeMaxSeconds] = useState(600);
  const [whisperApiTimeoutSeconds, setWhisperApiTimeoutSeconds] = useState(600);
  const [whisperMaxAttempts, setWhisperMaxAttempts] = useState(2);
  const [whisperPoolEnabled, setWhisperPoolEnabled] = useState(false);
  const [whisperPoolMaxRequests, setWhisperPoolMaxRequests] = useState(4);
  const [whisperPoolMaxEpisodes, setWhisperPoolMaxEpisodes] = useState(1);
  const [providersState, setProvidersState] = useState<ProvidersResponse | null>(null);
  const [providersError, setProvidersError] = useState<string | null>(null);

  const reloadProviders = () =>
    listProviders()
      .then((r) => { setProvidersState(r); setProvidersError(null); })
      .catch((e) => setProvidersError(getErrorMessage(e, 'Could not load providers.')));

  useEffect(() => { reloadProviders(); }, []);

  // Base URL to co-persist with a key or header save (#234). Skip if empty so a pre-hydration save doesn't clear it (#235).
  const providerDestination = (provider: ProviderName): { baseUrl?: string } => {
    const baseUrl = provider === 'openai' ? openaiBaseUrl
      : provider === 'systemone-compatible' ? systemoneBaseUrl
        : provider === 'whisper' ? whisperApiConfig.baseUrl : '';
    return baseUrl ? { baseUrl } : {};
  };
  const handleProviderKeySave = async (provider: ProviderName, apiKey: string) => {
    await updateProvider(provider, { apiKey, ...providerDestination(provider) });
    await reloadProviders();
    // A new key can lift a rate-limit hold server-side; refetch so the
    // paused banner does not sit there stale for the 30s staleTime.
    queryClient.invalidateQueries({ queryKey: ['rateLimitHold'] });
  };
  const handleProviderKeyClear = async (provider: ProviderName) => {
    await clearProvider(provider);
    await reloadProviders();
    queryClient.invalidateQueries({ queryKey: ['rateLimitHold'] });
  };
  const handleProviderKeyTest = (provider: ProviderName) => testProvider(provider);
  const handleProviderHeadersChange = async (provider: ProviderName, headers: Record<string, string | null>) => {
    await updateProvider(provider, { headers, ...providerDestination(provider) });
    await reloadProviders();
  };

  // The secondary slot's key has no dedicated /settings/providers/secondary
  // REST surface (unlike the primary keys): it saves/clears through the
  // main settings PUT and its only test is the end-to-end connection probe.
  // The slot's type and base URL go with a key or header save (#234) so the secret and its destination never split.
  // The base URL is sent only once touched, so a deliberate clear ('') commits but a pre-hydration '' does not (#235).
  const secondaryDestination = (): { secondaryProvider?: LlmProvider; secondaryProviderBaseUrl?: string } => ({
    ...(secondaryProvider ? { secondaryProvider } : {}),
    ...(secondaryBaseUrlDirty ? { secondaryProviderBaseUrl } : {}),
  });
  const handleSecondaryProviderKeySave = async (apiKey: string) => {
    await updateSettings({ secondaryProviderApiKey: apiKey, ...secondaryDestination() });
    setSecondaryBaseUrlDirty(false);
    await reloadSettingsAfterSecondaryKeyChange();
  };
  const handleSecondaryProviderKeyClear = async () => {
    await updateSettings({ secondaryProviderApiKey: '' });
    await reloadSettingsAfterSecondaryKeyChange();
  };
  const handleSecondaryProviderHeadersChange = async (headers: Record<string, string | null>) => {
    await updateSettings({ secondaryProviderHeaders: headers, ...secondaryDestination() });
    setSecondaryBaseUrlDirty(false);
    void reloadSettingsAfterSecondaryKeyChange();
    await queryClient.invalidateQueries({ queryKey: ['settings'] });
  };
  const reloadSettingsAfterSecondaryKeyChange = () => {
    queryClient.invalidateQueries({ queryKey: ['settings'] });
    // A secondary-key change only alters the secondary slot's catalog; refetch
    // just those model queries, not all four slots.
    queryClient.invalidateQueries({
      queryKey: ['models'],
      predicate: (q) => q.queryKey[2] === SLOT_SECONDARY,
    });
    return queryClient.invalidateQueries({ queryKey: ['rateLimitHold'] });
  };
  const [podcastSearchProvider, setPodcastSearchProvider] = useState('');
  const [podcastIndexApiKey, setPodcastIndexApiKey] = useState('');
  const [podcastIndexApiSecret, setPodcastIndexApiSecret] = useState('');
  const [retentionDays, setRetentionDays] = useState(30);
  const [originalRetentionDays, setOriginalRetentionDays] = useState(30);
  const [unfetchedRetentionDays, setUnfetchedRetentionDays] = useState(0);
  const [fetchedRetentionGraceDays, setFetchedRetentionGraceDays] = useState(3);
  const [keepOriginalAudio, setKeepOriginalAudio] = useState(true);
  const [softTimeoutMinutes, setSoftTimeoutMinutes] = useState(60);
  const [hardTimeoutMinutes, setHardTimeoutMinutes] = useState(120);
  const [timeoutsError, setTimeoutsError] = useState<string | null>(null);
  const [retentionEnabled, setRetentionEnabled] = useState(true);

  const {
    data: settings,
    isLoading: settingsLoading,
    dataUpdatedAt: settingsUpdatedAt,
    isError: settingsFailed,
    refetch: retrySettings,
    isFetching: settingsFetching,
  } = useQuery({
    queryKey: ['settings'],
    queryFn: getSettings,
  });
  const whisperBackendAvailability = useMemo(() => backendAvailability(settings), [settings]);

  // The Ad Reviewer pattern-update toggle and trim threshold use a separate endpoint but sit in the same
  // section; seeded into `reviewer` so the global Save writes them with the rest.
  const { data: reviewerSettings } = useQuery({
    queryKey: ['reviewerSettings'],
    queryFn: getReviewerSettings,
  });
  const { data: pricingFeeds } = useQuery({ ...feedsQueryOptions, select: (response) => response.feeds });

  // Per-phase model catalogs. detection/verification/chaptersProvider and reviewer.provider store a slot
  // ('primary'/'secondary', plus same_as_detection/same_as_pass), not a provider type, so each is resolved to a
  // type here to fetch a catalog. Mirrors llm_route.py's inheritance and secondary fallback.
  const resolveStageSlots = (
    secondaryUsable: boolean,
    overrides: Partial<{
      detectionProvider: string;
      verificationProvider: string;
      chaptersProvider: string;
      reviewProvider: string;
    }> = {},
  ): Record<StageKey, ProviderSlot> => {
    const detectionValue = overrides.detectionProvider ?? detectionProvider;
    const verificationValue = overrides.verificationProvider ?? verificationProvider;
    const chaptersValue = overrides.chaptersProvider ?? chaptersProvider;
    const reviewValue = overrides.reviewProvider ?? reviewer.provider;
    const detection: ProviderSlot = detectionValue === SLOT_SECONDARY && secondaryUsable
      ? SLOT_SECONDARY
      : SLOT_PRIMARY;
    const inherited = (configured: string): ProviderSlot => (configured === SLOT_SECONDARY
      ? (secondaryUsable ? SLOT_SECONDARY : SLOT_PRIMARY)
      : configured === SLOT_PRIMARY
        ? SLOT_PRIMARY
        : detection);
    return {
      detection,
      verification: inherited(verificationValue),
      chapters: inherited(chaptersValue),
      review: reviewValue === SAME_AS_PASS || !reviewValue
        ? detection
        : reviewValue === SLOT_SECONDARY && secondaryUsable
          ? SLOT_SECONDARY
          : SLOT_PRIMARY,
    };
  };
  // llm_route.py routes a stage to the secondary only when the slot is on and
  // has a saved type; without a type it falls back to the primary, so the
  // catalogs have to show the primary's models too.
  const stageSlots = resolveStageSlots(secondaryProviderEnabled && !!secondaryProvider);
  const detectionSlot = stageSlots.detection;
  const verificationSlot = stageSlots.verification;
  const chaptersSlot = stageSlots.chapters;
  const reviewSlot = stageSlots.review;
  const effectiveDetectionProvider = detectionSlot === SLOT_SECONDARY ? secondaryProvider : llmProvider;
  const effectiveVerificationProvider = verificationSlot === SLOT_SECONDARY ? secondaryProvider : llmProvider;
  const effectiveChaptersProvider = chaptersSlot === SLOT_SECONDARY ? secondaryProvider : llmProvider;
  const effectiveVerificationModel = effectiveStageModel(selectedModel, settings?.verificationModel?.value, verificationModel);
  const effectiveChaptersModel = effectiveStageModel(selectedModel, settings?.chaptersModel?.value, chaptersModel);
  const chapterModel = effectiveChaptersModel;
  const unsupportedChaptersRoute = isSystemOneRoute(effectiveChaptersProvider, chapterModel)
    ? systemOneRouteLabel(effectiveChaptersProvider, chapterModel)
    : null;
  const effectiveReviewProvider = reviewer.provider === SLOT_SECONDARY || reviewer.provider === SLOT_PRIMARY
    ? (reviewSlot === SLOT_SECONDARY ? secondaryProvider : llmProvider)
    // same_as_pass (or an unset/legacy value): inherits the pass's own
    // provider, so no separate catalog is fetched. Callers fall back
    // to the detection catalog.
    : null;
  const reviewProviders = reviewer.provider === SAME_AS_PASS || !reviewer.provider
    ? [effectiveDetectionProvider, effectiveVerificationProvider]
    : [effectiveReviewProvider ?? '', effectiveReviewProvider ?? ''];
  const reviewModels = effectiveReviewModels(
    reviewer.provider,
    reviewer.model,
    [selectedModel, effectiveVerificationModel],
  );
  const cleanupProvider = settings?.patternCleanupProvider?.value;
  const cleanupSlot = cleanupProvider === SLOT_SECONDARY && secondaryProviderEnabled && secondaryProvider
    ? SLOT_SECONDARY : cleanupProvider === SLOT_PRIMARY || cleanupProvider === SLOT_SECONDARY
      ? SLOT_PRIMARY : detectionSlot;
  const pricingModelIds = activePricingModelIds({
    detection: { provider: effectiveDetectionProvider, model: selectedModel },
    verification: { provider: effectiveVerificationProvider, model: effectiveVerificationModel },
    verificationEnabled: verificationPricingEnabled(settings?.skipSecondPass?.value ?? false, pricingFeeds),
    reviewer,
    chapters: { provider: effectiveChaptersProvider, model: effectiveChaptersModel },
    cleanup: {
      provider: cleanupSlot === SLOT_SECONDARY ? secondaryProvider : llmProvider,
      model: settings?.patternCleanupModel?.value ?? selectedModel,
    },
    standby: failoverLlm,
  });

  const identityForSlot = (
    slot: ProviderSlot,
    overrides: Partial<{
      llmProvider: LlmProvider;
      openaiBaseUrl: string;
      systemoneBaseUrl: string;
      secondaryProvider: LlmProvider | '';
      secondaryProviderBaseUrl: string;
    }> = {},
  ) => providerAccountIdentity(slot, {
    primary: overrides.llmProvider ?? llmProvider,
    secondary: overrides.secondaryProvider ?? secondaryProvider,
  }, {
    primary: (overrides.llmProvider ?? llmProvider) === LLM_PROVIDERS.SYSTEMONE_COMPATIBLE
      ? overrides.systemoneBaseUrl ?? systemoneBaseUrl
      : overrides.openaiBaseUrl ?? openaiBaseUrl,
    secondary: overrides.secondaryProviderBaseUrl ?? secondaryProviderBaseUrl,
  });

  const clearModelsForMovedStages = (
    nextSlots: Record<StageKey, ProviderSlot>,
    overrides: Partial<{
      llmProvider: LlmProvider;
      openaiBaseUrl: string;
      systemoneBaseUrl: string;
      secondaryProvider: LlmProvider | '';
      secondaryProviderBaseUrl: string;
    }> = {},
    previousSlots = stageSlots,
  ) => {
    // Saved models survive None: the server keeps them and clears only what a changed account makes stale.
    if (llmProvider === LLM_PROVIDERS.NONE || (overrides.llmProvider ?? llmProvider) === LLM_PROVIDERS.NONE) return;
    if (identityForSlot(previousSlots.detection) !== identityForSlot(nextSlots.detection, overrides)) {
      setSelectedModel('');
    }
    if (identityForSlot(previousSlots.verification) !== identityForSlot(nextSlots.verification, overrides)) {
      setVerificationModel('');
    }
    if (identityForSlot(previousSlots.chapters) !== identityForSlot(nextSlots.chapters, overrides)) {
      setChaptersModel('');
    }
    const nextReviewSlot = nextSlots.review;
    if ((reviewer.provider === SLOT_PRIMARY || reviewer.provider === SLOT_SECONDARY)
        && reviewer.model && reviewer.model !== SAME_AS_PASS
        && identityForSlot(previousSlots.review) !== identityForSlot(nextReviewSlot, overrides)) {
      setReviewer((prev) => ({ ...prev, model: '' }));
    }
  };

  const handleSecondaryProviderEnabledChange = (enabled: boolean) => {
    const nextProvider = enabled && !secondaryProvider ? LLM_PROVIDERS.ANTHROPIC : secondaryProvider;
    const nextSlots = resolveStageSlots(enabled && !!nextProvider);
    clearModelsForMovedStages(nextSlots, { secondaryProvider: nextProvider });
    setSecondaryProviderEnabled(enabled);
    if (enabled) {
      // Seed a concrete type so the type select and its dependent controls
      // never render blank; the user can change it before saving.
      if (!secondaryProvider) setSecondaryProvider(nextProvider);
      return;
    }
    const reverted = reconcileStageSlotsForSecondaryToggle(false, {
      detectionProvider, verificationProvider, chaptersProvider,
      reviewProvider: reviewer.provider,
    });
    if (reverted.detectionProvider !== detectionProvider) setDetectionProvider(reverted.detectionProvider);
    if (reverted.verificationProvider !== verificationProvider) setVerificationProvider(reverted.verificationProvider);
    if (reverted.chaptersProvider !== chaptersProvider) setChaptersProvider(reverted.chaptersProvider);
    if (reverted.reviewProvider !== reviewer.provider) {
      setReviewer((prev) => ({ ...prev, provider: reverted.reviewProvider }));
    }
  };

  const handleSecondaryProviderChange = (provider: LlmProvider) => {
    const slots = resolveStageSlots(true);
    clearModelsForMovedStages(slots, { secondaryProvider: provider }, slots);
    setSecondaryProvider(provider);
    // The base URL belongs to the old endpoint; clear it (and mark it touched)
    // so an inline key save commits the clear, not a stale URL (#235).
    setSecondaryProviderBaseUrl('');
    setSecondaryBaseUrlDirty(true);
  };

  const handlePrimaryProviderChange = (provider: LlmProvider) => {
    clearModelsForMovedStages(stageSlots, { llmProvider: provider });
    setLlmProvider(provider);
  };

  const handleAccountBaseUrlChange = (slot: ProviderSlot, url: string) => {
    const nextSlots = stageSlots;
    if (slot === SLOT_PRIMARY) {
      clearModelsForMovedStages(nextSlots, { openaiBaseUrl: url });
      setOpenaiBaseUrl(url);
    } else {
      clearModelsForMovedStages(nextSlots, { secondaryProviderBaseUrl: url });
      setSecondaryProviderBaseUrl(url);
      setSecondaryBaseUrlDirty(true);
    }
  };
  const handleSystemOneBaseUrlChange = (url: string) => {
    clearModelsForMovedStages(stageSlots, { systemoneBaseUrl: url });
    setSystemoneBaseUrl(url);
  };

  const changeStageRoute = (stage: StageKey, slot: string) => {
    const overrides = {
      detectionProvider: stage === 'detection' ? slot : detectionProvider,
      verificationProvider: stage === 'verification' ? slot : verificationProvider,
      chaptersProvider: stage === 'chapters' ? slot : chaptersProvider,
    };
    const nextSlots = resolveStageSlots(secondaryProviderEnabled && !!secondaryProvider, overrides);
    clearModelsForMovedStages(nextSlots);
    if (stage === 'detection') setDetectionProvider(slot);
    if (stage === 'verification') setVerificationProvider(slot);
    if (stage === 'chapters') setChaptersProvider(slot);
  };

  const handleReviewerChange = (next: typeof reviewer) => {
    let value = next;
    if (next.provider !== reviewer.provider && reviewer.model && reviewer.model !== SAME_AS_PASS) {
      const nextSlots = resolveStageSlots(
        secondaryProviderEnabled && !!secondaryProvider,
        { reviewProvider: next.provider },
      );
      if (identityForSlot(stageSlots.review) !== identityForSlot(nextSlots.review)) {
        value = { ...next, model: '' };
      }
    }
    setReviewer(value);
  };

  // The saved flag, not the select, so a pending choice cannot flip the sections before Save.
  const llmEnabled = isLlmEnabled(settings);
  // Bounds and defaults come from the server; the literals only cover an older server.
  const transcriptionLimit = (
    entry: { min?: number; max?: number } | undefined, dflt: number | undefined,
    fallback: { min: number; max: number; fallback: number },
  ) => ({ ...limitsOf(entry, fallback), fallback: dflt ?? fallback.fallback });
  const transcriptionLimits = {
    gpuTranscribeMaxConcurrent: transcriptionLimit(
      settings?.gpuTranscribeMaxConcurrent, settings?.defaults?.gpuTranscribeMaxConcurrent, { min: 1, max: 8, fallback: 1 }),
    whisperCpuThreads: transcriptionLimit(
      settings?.whisperCpuThreads, settings?.defaults?.whisperCpuThreads, { min: 0, max: 64, fallback: 0 }),
    parakeetCpuWorkers: transcriptionLimit(
      settings?.parakeetCpuWorkers, settings?.defaults?.parakeetCpuWorkers, { min: 1, max: 16, fallback: 1 }),
    tailRetranscribeMinSeconds: transcriptionLimit(
      settings?.tailRetranscribeMinSeconds, settings?.defaults?.tailRetranscribeMinSeconds, { min: 0, max: 7200, fallback: 10 }),
    tailRetranscribeMaxSeconds: transcriptionLimit(
      settings?.tailRetranscribeMaxSeconds, settings?.defaults?.tailRetranscribeMaxSeconds, { min: 0, max: 7200, fallback: 600 }),
  };
  const catalogsEnabled = !settingsLoading && llmEnabled && llmProvider !== LLM_PROVIDERS.NONE;
  const detectionCatalog = useModelCatalog(effectiveDetectionProvider, detectionSlot, catalogsEnabled);
  const verificationCatalog = useModelCatalog(effectiveVerificationProvider, verificationSlot, catalogsEnabled);
  const chaptersCatalog = useModelCatalog(effectiveChaptersProvider, chaptersSlot, catalogsEnabled);
  const reviewFetch = useModelCatalog(effectiveReviewProvider ?? '', reviewSlot, catalogsEnabled);
  // same_as_pass fetches no catalog of its own; the (disabled) select still
  // lists detection's models so a stored value renders.
  const reviewCatalog = effectiveReviewProvider
    ? reviewFetch
    : { ...reviewFetch, models: detectionCatalog.models };
  // Fetch standby models and poll failover only while its card is visible.
  const [failoverOpen, setFailoverOpen] = useCollapsibleOpen(FAILOVER_STORAGE_KEY);
  const [searchMatches, setSearchMatches] = useState<Set<string> | null>(null);
  // Settings sits above the search provider, so it applies the shared rule to its own match state.
  const failoverVisible = sectionVisible(searchMatches, FAILOVER_STORAGE_KEY, failoverOpen);
  const failoverCatalog = useModelCatalog(
    failoverLlm.provider, 'failover', catalogsEnabled && failoverLlm.enabled === true && failoverVisible,
  );
  const { data: failoverOverview, isLoading: failoverOverviewLoading } = useQuery({
    queryKey: failoverQueryKey,
    queryFn: getFailover,
    enabled: failoverVisible,
    refetchInterval: 30_000,
  });
  // One mutation for trigger, cancel and probe so the card shows a single
  // pending state and only the latest action's error.
  const failoverAction = useMutation({
    mutationFn: ({ kind, target }: { kind: 'trigger' | 'cancel' | 'probe'; target?: FailoverTargetName }): Promise<unknown> => {
      if (kind === 'probe') return probeFailover();
      return kind === 'trigger' ? triggerFailover(target!) : cancelFailover(target!);
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: failoverQueryKey });
      queryClient.invalidateQueries({ queryKey: ['status'] });
    },
  });

  const { data: whisperModels } = useQuery({
    queryKey: ['whisperModels'],
    queryFn: getWhisperModels,
  });

  const { data: status, isLoading: statusLoading } = useQuery({
    queryKey: ['status'],
    queryFn: () => getSystemStatus(),
    refetchInterval: (query) => systemStatusRefetchInterval(
      query.state.data as SystemStatus | undefined,
    ),
  });

  const { data: retention } = useQuery({
    queryKey: ['retention'],
    queryFn: getRetention,
  });

  const { data: processingTimeouts } = useQuery({
    queryKey: ['processing-timeouts'],
    queryFn: getProcessingTimeouts,
  });

  const { data: audioSettings } = useQuery({
    queryKey: ['audio-settings'],
    queryFn: getAudioSettings,
  });

  // The System Status section uses defaultOpen on its CollapsibleSection (see SystemStatusSection.tsx), so it
  // starts expanded on first visit; afterwards the user's persisted collapsed/expanded preference is respected.

  // /settings#<anchorId>: the CollapsibleSection with that anchorId opens, scrolls and takes focus.
  const sectionTarget = location.hash.length > 1
    ? { id: LEGACY_ANCHORS[decodeURIComponent(location.hash.slice(1))] ?? decodeURIComponent(location.hash.slice(1)), seq: location.key }
    : null;
  const [activeCategory, setActiveCategory] = useState<SettingsCategoryId>('general');
  const targetKey = sectionTarget ? `${sectionTarget.id}:${sectionTarget.seq ?? ''}` : null;
  // Re-runs once settings load, when the panels first render. The target lives in a hidden panel until its category is active; the section's reveal re-aligns on the layout change.
  useLayoutEffect(() => {
    const category = sectionTarget ? categoryOfAnchor(sectionTarget.id) : null;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (category) setActiveCategory(category);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [targetKey, settingsLoading]);

  // Sync form fields with server data via a during-render compare (the React 19 alternative to a
  // useEffect+setState). useSyncFromQuery holds the snapshot+conditional-setState pattern; staying render-phase
  // keeps the seed off useEffect.
  useSyncFromQuery(retention, (r, previous) => {
    if (previous && (retentionDays !== (previous.retentionDays || 30)
      || originalRetentionDays !== (previous.originalRetentionDays ?? previous.retentionDays ?? 30)
      || retentionEnabled !== previous.enabled
      || unfetchedRetentionDays !== (previous.unfetchedRetentionDays ?? 0)
      || fetchedRetentionGraceDays !== (previous.fetchedRetentionGraceDays ?? 3))) return;
    setRetentionDays(r.retentionDays || 30);
    setOriginalRetentionDays(r.originalRetentionDays ?? r.retentionDays ?? 30);
    setRetentionEnabled(r.enabled);
    setUnfetchedRetentionDays(r.unfetchedRetentionDays ?? 0);
    setFetchedRetentionGraceDays(r.fetchedRetentionGraceDays ?? 3);
  });

  useSyncFromQuery(processingTimeouts, (t, previous) => {
    if (previous && (softTimeoutMinutes !== Math.round(previous.softTimeoutSeconds / 60)
      || hardTimeoutMinutes !== Math.round(previous.hardTimeoutSeconds / 60))) return;
    setSoftTimeoutMinutes(Math.round(t.softTimeoutSeconds / 60));
    setHardTimeoutMinutes(Math.round(t.hardTimeoutSeconds / 60));
  });

  useSyncFromQuery(reviewerSettings, (rs, previous) => {
    if (previous && (reviewer.updatePatterns !== previous.updatePatternsFromReviewerAdjustments
      || reviewer.minTrimThreshold !== previous.minTrimThreshold)) return;
    setReviewer((prev) => ({
      ...prev,
      updatePatterns: rs.updatePatternsFromReviewerAdjustments,
      minTrimThreshold: rs.minTrimThreshold,
    }));
  });

  useSyncFromQuery(audioSettings, (a) => {
    setKeepOriginalAudio(a.keepOriginalAudio);
  });

  const audioSettingsMutation = useMutation({
    mutationFn: (keep: boolean) => updateAudioSettings(keep),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['audio-settings'] }),
  });

  const retentionMutation = useMutation({
    mutationFn: ({ days, originalDays, unfetchedDays, graceDays }: {
      days: number; originalDays: number; unfetchedDays: number; graceDays: number;
    }) =>
      updateRetention(days, originalDays, {
        unfetchedRetentionDays: unfetchedDays,
        fetchedRetentionGraceDays: graceDays,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['retention'] });
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  const processingTimeoutsMutation = useMutation({
    mutationFn: ({ soft, hard }: { soft: number; hard: number }) =>
      updateProcessingTimeouts(soft, hard),
    onMutate: () => setTimeoutsError(null),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['processing-timeouts'] });
    },
    onError: (err: Error) => setTimeoutsError(err.message || 'Could not save settings.'),
  });

  // The field registry. Each row appears exactly once; everything else
  // (hydration, diff payload, dirty detection) is derived from it. Rebuilt
  // per render so `value` always reflects current state (cheap).
  const FIELDS: FieldSpec[] = [
    // Prompts (no defaults: a cleared box round-trips as '').
    { key: 'systemPrompt', kind: 'str', value: systemPrompt, set: setSystemPrompt },
    { key: 'verificationPrompt', kind: 'str', value: verificationPrompt, set: setVerificationPrompt },
    { key: 'chapterPrompt', kind: 'str', value: chapterPrompt, set: setChapterPrompt },
    { key: 'systemPromptOverride', kind: 'str', value: systemPromptOverride, set: setSystemPromptOverride },
    { key: 'verificationPromptOverride', kind: 'str', value: verificationPromptOverride, set: setVerificationPromptOverride },
    { key: 'chapterPromptOverride', kind: 'str', value: chapterPromptOverride, set: setChapterPromptOverride },
    { key: 'patternCleanupPrompt', kind: 'str', value: patternCleanupPrompt, set: setPatternCleanupPrompt },
    // Ad reviewer (nested `reviewer` state; updatePatterns/minTrimThreshold
    // save via /settings/reviewer and are diffed by reviewerPatternsChanged).
    { key: 'reviewPrompt', kind: 'str', value: reviewer.reviewPrompt, obj: 'reviewer', prop: 'reviewPrompt' },
    { key: 'resurrectPrompt', kind: 'str', value: reviewer.resurrectPrompt, obj: 'reviewer', prop: 'resurrectPrompt' },
    { key: 'reviewPromptOverride', kind: 'str', value: reviewer.reviewPromptOverride, obj: 'reviewer', prop: 'reviewPromptOverride' },
    { key: 'resurrectPromptOverride', kind: 'str', value: reviewer.resurrectPromptOverride, obj: 'reviewer', prop: 'resurrectPromptOverride' },
    { key: 'enableAdReview', kind: 'val', useDefault: true, value: reviewer.enabled, obj: 'reviewer', prop: 'enabled' },
    { key: 'reviewModel', kind: 'str', useDefault: true, value: reviewer.model, obj: 'reviewer', prop: 'model', preserveExplicitBlank: true },
    { key: 'reviewProvider', kind: 'str', useDefault: true, value: reviewer.provider, obj: 'reviewer', prop: 'provider' },
    { key: 'reviewMaxBoundaryShift', kind: 'val', useDefault: true, value: reviewer.maxShift, obj: 'reviewer', prop: 'maxShift' },
    { key: 'adReviewerParallelAds', kind: 'val', useDefault: true, value: reviewer.parallelAds, obj: 'reviewer', prop: 'parallelAds' },
    { key: 'reviewerAudioEnabled', kind: 'val', literal: false, value: reviewer.audioEnabled, obj: 'reviewer', prop: 'audioEnabled' },
    { key: 'reviewerAudioPaddingSeconds', kind: 'val', literal: 30, value: reviewer.audioPadding, obj: 'reviewer', prop: 'audioPadding' },
    { key: 'reviewerCalibrationOnChange', kind: 'val', useDefault: true, literal: true, value: reviewer.calibrationOnChange, obj: 'reviewer', prop: 'calibrationOnChange' },
    // Models
    { key: 'claudeModel', kind: 'str', value: selectedModel, set: setSelectedModel, preserveExplicitBlank: true },
    { key: 'verificationModel', kind: 'str', value: verificationModel, set: setVerificationModel, preserveExplicitBlank: true },
    { key: 'chaptersModel', kind: 'str', value: chaptersModel, set: setChaptersModel, preserveExplicitBlank: true },
    // Per-phase provider overrides: SLOT values, not provider types (see
    // llm_route.py). Detection's own unset baseline is 'primary';
    // verification/chapters' is 'same_as_detection'.
    { key: 'detectionProvider', kind: 'str', literal: SLOT_PRIMARY, value: detectionProvider, set: setDetectionProvider },
    { key: 'verificationProvider', kind: 'str', literal: 'same_as_detection', value: verificationProvider, set: setVerificationProvider },
    { key: 'chaptersProvider', kind: 'str', literal: 'same_as_detection', value: chaptersProvider, set: setChaptersProvider },
    { key: 'whisperModel', kind: 'str', useDefault: true, value: whisperModel, set: setWhisperModel },
    // Providers
    { key: 'llmProvider', kind: 'str', useDefault: true, value: llmProvider, set: (v) => setLlmProvider(v as LlmProvider) },
    { key: 'podcastSearchProvider', kind: 'str', value: podcastSearchProvider, set: setPodcastSearchProvider },
    { key: 'openaiBaseUrl', kind: 'str', useDefault: true, value: openaiBaseUrl, set: setOpenaiBaseUrl },
    { key: 'systemoneBaseUrl', kind: 'str', value: systemoneBaseUrl, set: setSystemoneBaseUrl },
    // Secondary provider (off by default; the key itself saves separately,
    // like the primary keys, not through this batch).
    { key: 'secondaryProviderEnabled', kind: 'val', literal: false, value: secondaryProviderEnabled, set: setSecondaryProviderEnabled },
    { key: 'secondaryProvider', kind: 'str', value: secondaryProvider, set: (v) => setSecondaryProvider(v as LlmProvider | '') },
    { key: 'secondaryProviderBaseUrl', kind: 'str', value: secondaryProviderBaseUrl, set: setSecondaryProviderBaseUrl },
    // Per-provider timeout/retries overrides (#806); blank (null) inherits
    // the provider type's default instead of a literal fallback.
    { key: 'providerATimeoutSeconds', kind: 'val', literal: null, value: providerATimeoutSeconds, set: setProviderATimeoutSeconds },
    { key: 'providerAMaxRetries', kind: 'val', literal: null, value: providerAMaxRetries, set: setProviderAMaxRetries },
    { key: 'providerBTimeoutSeconds', kind: 'val', literal: null, value: providerBTimeoutSeconds, set: setProviderBTimeoutSeconds },
    { key: 'providerBMaxRetries', kind: 'val', literal: null, value: providerBMaxRetries, set: setProviderBMaxRetries },
    { key: 'providerRequestsPerMin', kind: 'val', useDefault: true, literal: 0, value: providerRequestsPerMin, set: setProviderRequestsPerMin },
    { key: 'providerRequestsPerDay', kind: 'val', useDefault: true, literal: 0, value: providerRequestsPerDay, set: setProviderRequestsPerDay },
    { key: 'providerRequestsPerDayResetTimezone', kind: 'str', useDefault: true, literal: 'UTC', value: providerRequestsPerDayResetTimezone, set: setProviderRequestsPerDayResetTimezone },
    { key: 'secondaryProviderRequestsPerMin', kind: 'val', useDefault: true, literal: 0, value: secondaryProviderRequestsPerMin, set: setSecondaryProviderRequestsPerMin },
    { key: 'secondaryProviderRequestsPerDay', kind: 'val', useDefault: true, literal: 0, value: secondaryProviderRequestsPerDay, set: setSecondaryProviderRequestsPerDay },
    { key: 'secondaryProviderRequestsPerDayResetTimezone', kind: 'str', useDefault: true, literal: 'UTC', value: secondaryProviderRequestsPerDayResetTimezone, set: setSecondaryProviderRequestsPerDayResetTimezone },
    { key: 'providerTokensPerMin', kind: 'val', useDefault: true, literal: 0, value: providerTokensPerMin, set: setProviderTokensPerMin },
    { key: 'secondaryProviderTokensPerMin', kind: 'val', useDefault: true, literal: 0, value: secondaryProviderTokensPerMin, set: setSecondaryProviderTokensPerMin },
    { key: 'pricingSourceMode', kind: 'str', useDefault: true, value: pricingSourceMode, set: setPricingSourceMode },
    // Provider failover (#806); timeout/retries blank (null) inherit the type default.
    { key: 'failoverLlmEnabled', kind: 'val', literal: false, value: failoverLlm.enabled, obj: 'failoverLlm', prop: 'enabled' },
    { key: 'failoverLlmProvider', kind: 'str', value: failoverLlm.provider, obj: 'failoverLlm', prop: 'provider' },
    { key: 'failoverLlmBaseUrl', kind: 'str', value: failoverLlm.baseUrl, obj: 'failoverLlm', prop: 'baseUrl' },
    { key: 'failoverLlmTimeoutSeconds', kind: 'val', literal: null, value: failoverLlm.timeoutSeconds, obj: 'failoverLlm', prop: 'timeoutSeconds' },
    { key: 'failoverLlmMaxRetries', kind: 'val', literal: null, value: failoverLlm.maxRetries, obj: 'failoverLlm', prop: 'maxRetries' },
    { key: 'failoverLlmDetectionModel', kind: 'str', value: failoverLlm.detectionModel, obj: 'failoverLlm', prop: 'detectionModel', preserveExplicitBlank: true },
    { key: 'failoverLlmReviewModel', kind: 'str', value: failoverLlm.reviewModel, obj: 'failoverLlm', prop: 'reviewModel', preserveExplicitBlank: true },
    { key: 'failoverLlmVerificationModel', kind: 'str', value: failoverLlm.verificationModel, obj: 'failoverLlm', prop: 'verificationModel', preserveExplicitBlank: true },
    { key: 'failoverLlmChaptersModel', kind: 'str', value: failoverLlm.chaptersModel, obj: 'failoverLlm', prop: 'chaptersModel', preserveExplicitBlank: true },
    { key: 'failoverWhisperEnabled', kind: 'val', literal: false, value: failoverWhisper.enabled, obj: 'failoverWhisper', prop: 'enabled' },
    { key: 'failoverWhisperBackend', kind: 'str', useDefault: true, value: failoverWhisper.backend, obj: 'failoverWhisper', prop: 'backend' },
    { key: 'failoverWhisperModel', kind: 'str', value: failoverWhisper.model, obj: 'failoverWhisper', prop: 'model' },
    { key: 'failoverWhisperApiBaseUrl', kind: 'str', value: failoverWhisper.apiBaseUrl, obj: 'failoverWhisper', prop: 'apiBaseUrl' },
    { key: 'failoverWhisperApiModel', kind: 'str', useDefault: true, value: failoverWhisper.apiModel, obj: 'failoverWhisper', prop: 'apiModel' },
    { key: 'failoverWhisperApiTimeoutSeconds', kind: 'val', literal: 600, value: failoverWhisper.apiTimeoutSeconds, obj: 'failoverWhisper', prop: 'apiTimeoutSeconds' },
    { key: 'failoverWhisperMaxAttempts', kind: 'val', literal: null, value: failoverWhisper.maxAttempts, obj: 'failoverWhisper', prop: 'maxAttempts' },
    { key: 'failoverWhisperLanguage', kind: 'str', value: failoverWhisper.language, obj: 'failoverWhisper', prop: 'language' },
    { key: 'failoverProbeIntervalMinutes', kind: 'val', useDefault: true, literal: 5, value: failoverProbeIntervalMinutes, set: setFailoverProbeIntervalMinutes },
    { key: 'failoverRecoveryProbes', kind: 'val', useDefault: true, literal: 3, value: failoverRecoveryProbes, set: setFailoverRecoveryProbes },
    // Transcription
    { key: 'whisperBackend', kind: 'str', useDefault: true, value: whisperBackend, set: (v) => setWhisperBackend(v as WhisperBackend) },
    { key: 'whisperApiBaseUrl', kind: 'str', value: whisperApiConfig.baseUrl, obj: 'whisperApi', prop: 'baseUrl' },
    { key: 'whisperApiModel', kind: 'str', useDefault: true, value: whisperApiConfig.model, obj: 'whisperApi', prop: 'model' },
    { key: 'whisperLanguage', kind: 'str', useDefault: true, value: whisperLanguage, set: setWhisperLanguage },
    { key: 'whisperDevice', kind: 'str', useDefault: true, value: whisperDevice, set: setWhisperDevice },
    { key: 'whisperComputeType', kind: 'str', useDefault: true, value: whisperComputeType, set: setWhisperComputeType },
    { key: 'localModelIdleUnloadSeconds', kind: 'val', useDefault: true, literal: 1800, value: localModelIdleUnloadSeconds, set: setLocalModelIdleUnloadSeconds },
    { key: 'transcribeMaxChunkSeconds', kind: 'val', useDefault: true, literal: 600, value: transcribeMaxChunkSeconds, set: setTranscribeMaxChunkSeconds },
    { key: 'transcribeConcurrentChunks', kind: 'val', useDefault: true, literal: 4, value: transcribeConcurrentChunks, set: setTranscribeConcurrentChunks },
    { key: 'gpuTranscribeMaxConcurrent', kind: 'val', useDefault: true, literal: 1, value: gpuTranscribeMaxConcurrent, set: setGpuTranscribeMaxConcurrent },
    { key: 'whisperCpuThreads', kind: 'val', useDefault: true, literal: 0, value: whisperCpuThreads, set: setWhisperCpuThreads },
    { key: 'tailRetranscribeMinSeconds', kind: 'val', useDefault: true, literal: 10, value: tailRetranscribeMinSeconds, set: setTailRetranscribeMinSeconds },
    { key: 'tailRetranscribeMaxSeconds', kind: 'val', useDefault: true, literal: 600, value: tailRetranscribeMaxSeconds, set: setTailRetranscribeMaxSeconds },
    { key: 'parakeetCpuWorkers', kind: 'val', useDefault: true, literal: 1, value: parakeetCpuWorkers, set: setParakeetCpuWorkers },
    { key: 'parakeetQuantization', kind: 'str', useDefault: true, value: parakeetQuantization, set: setParakeetQuantization },
    { key: 'transcribeChunkOverlapSeconds', kind: 'val', useDefault: true, literal: 30, value: transcribeChunkOverlapSeconds, set: setTranscribeChunkOverlapSeconds },
    { key: 'whisperApiTimeoutSeconds', kind: 'val', useDefault: true, literal: 600, value: whisperApiTimeoutSeconds, set: setWhisperApiTimeoutSeconds },
    { key: 'whisperMaxAttempts', kind: 'val', useDefault: true, literal: 2, value: whisperMaxAttempts, set: setWhisperMaxAttempts },
    { key: 'whisperPoolEnabled', kind: 'val', useDefault: true, literal: false, value: whisperPoolEnabled, set: setWhisperPoolEnabled },
    { key: 'whisperPoolMaxRequests', kind: 'val', useDefault: true, literal: 4, value: whisperPoolMaxRequests, set: setWhisperPoolMaxRequests },
    { key: 'whisperPoolMaxEpisodes', kind: 'val', useDefault: true, literal: 1, value: whisperPoolMaxEpisodes, set: setWhisperPoolMaxEpisodes },
    // Audio output
    { key: 'streamJitEnabled', kind: 'val', useDefault: true, value: streamJitEnabled, set: setStreamJitEnabled },
    { key: 'streamFollowupEnabled', kind: 'val', useDefault: true, value: streamFollowupEnabled, set: setStreamFollowupEnabled },
    { key: 'episodeStreamPlayerEnabled', kind: 'val', useDefault: true, value: episodeStreamPlayerEnabled, set: setEpisodeStreamPlayerEnabled },
    { key: 'streamFirstChunkSeconds', kind: 'val', useDefault: true, literal: 0, value: streamFirstChunkSeconds, set: setStreamFirstChunkSeconds, ...issueOf('streamFirstChunkSeconds') },
    { key: 'streamBitrate', kind: 'str', useDefault: true, value: streamBitrate, set: setStreamBitrate },
    { key: 'streamChunkSeconds', kind: 'val', useDefault: true, literal: 60, value: streamChunkSeconds, set: setStreamChunkSeconds, ...issueOf('streamChunkSeconds') },
    { key: 'streamSlots', kind: 'val', useDefault: true, literal: 1, value: streamSlots, set: setStreamSlots, ...issueOf('streamSlots') },
    { key: 'streamHoldsPerWorker', kind: 'val', useDefault: true, literal: 4, value: streamHoldsPerWorker, set: setStreamHoldsPerWorker, ...issueOf('streamHoldsPerWorker') },
    { key: 'audioBitrate', kind: 'str', useDefault: true, value: audioBitrate, set: setAudioBitrate },
    { key: 'audioEncoderCompressionLevel', kind: 'str', useDefault: true, value: audioEncoderCompressionLevel, set: setAudioEncoderCompressionLevel },
    { key: 'audioReplacementSoundEnabled', kind: 'val', useDefault: true, value: audioReplacementSoundEnabled, set: setAudioReplacementSoundEnabled },
    { key: 'audioMp3StreamCopyEnabled', kind: 'val', useDefault: true, value: audioMp3StreamCopyEnabled, set: setAudioMp3StreamCopyEnabled },
    { key: 'audioNormalizeEnabled', kind: 'val', useDefault: true, value: audioNormalizeEnabled, set: setAudioNormalizeEnabled },
    { key: 'audioNormalizeIntensity', kind: 'str', useDefault: true, value: audioNormalizeIntensity, set: setAudioNormalizeIntensity },
    { key: 'skipFlacCompression', kind: 'val', useDefault: true, value: skipFlacCompression, set: setSkipFlacCompression },
    { key: 'transcribeRawApiChunks', kind: 'val', useDefault: true, value: transcribeRawApiChunks, set: setTranscribeRawApiChunks },
    { key: 'maxArtworkBytes', kind: 'val', useDefault: true, value: maxArtworkBytes, set: setMaxArtworkBytes },
    { key: 'maxRssBytes', kind: 'val', useDefault: true, value: maxRssBytes, set: setMaxRssBytes },
    { key: 'maxAudioDownloadMb', kind: 'val', useDefault: true, value: maxAudioDownloadMb, set: setMaxAudioDownloadMb },
    { key: 'localUploadMaxMb', kind: 'val', useDefault: true, value: localUploadMaxMb, set: setLocalUploadMaxMb },
    // Global behavior / output toggles
    { key: 'autoProcessEnabled', kind: 'val', useDefault: true, value: autoProcessEnabled, set: setAutoProcessEnabled },
    { key: 'autoProcessMaxAgeHours', kind: 'val', useDefault: true, literal: AUTO_PROCESS_WINDOW.default, value: autoProcessMaxAgeHours, set: setAutoProcessMaxAgeHours },
    { key: 'feedAddBackfillCount', kind: 'val', useDefault: true, literal: FEED_ADD_BACKFILL.default, value: feedAddBackfillCount, set: setFeedAddBackfillCount },
    { key: 'onlyExposeProcessedDefault', kind: 'val', useDefault: true, value: onlyExposeProcessedDefault, set: setOnlyExposeProcessedDefault },
    { key: 'feedItunesBlock', kind: 'val', useDefault: true, value: feedItunesBlock, set: setFeedItunesBlock },
    { key: 'requireManualApprovalDefault', kind: 'val', literal: false, value: requireManualApprovalDefault, set: setRequireManualApprovalDefault },
    { key: 'preciseCutEdges', kind: 'val', useDefault: true, literal: false, value: preciseCutEdges, set: setPreciseCutEdges },
    { key: 'cutEdgePauseDropDb', kind: 'val', useDefault: true, literal: 15, value: cutEdgePauseDropDb, set: setCutEdgePauseDropDb },
    { key: 'cutEdgeCrossfadeMs', kind: 'val', useDefault: true, literal: 40, value: cutEdgeCrossfadeMs, set: setCutEdgeCrossfadeMs },
    { key: 'heldWidenSeconds', kind: 'val', useDefault: true, literal: 0, value: heldWidenSeconds, set: setHeldWidenSeconds },
    { key: 'whatsNewOnUpgrade', kind: 'val', literal: true, value: whatsNewOnUpgrade, set: setWhatsNewOnUpgrade },
    { key: 'artworkWatermarkEnabled', kind: 'val', useDefault: true, value: artworkWatermarkEnabled, set: setArtworkWatermarkEnabled },
    { key: 'artworkBadgePosition', kind: 'str', useDefault: true, value: artworkBadgePosition, set: (v) => setArtworkBadgePosition(v as BadgePosition) },
    { key: 'lowAdYieldAction', kind: 'str', useDefault: true, value: lowAdYieldAction, set: (v) => setLowAdYieldAction(v as LowAdYieldAction) },
    { key: 'episodeLogRetentionDays', kind: 'val', useDefault: true, literal: 30, value: episodeLogRetentionDays, set: setEpisodeLogRetentionDays },
    { key: 'episodeLogLevel', kind: 'str', useDefault: true, value: episodeLogLevel, set: (v) => setEpisodeLogLevel(v as EpisodeLogLevel) },
    { key: 'vttTranscriptsEnabled', kind: 'val', useDefault: true, value: vttTranscriptsEnabled, set: setVttTranscriptsEnabled },
    { key: 'chaptersEnabled', kind: 'val', useDefault: true, value: chaptersEnabled, set: setChaptersEnabled },
    { key: 'chaptersInNotes', kind: 'val', useDefault: true, value: chaptersInNotes, set: setChaptersInNotes },
    { key: 'reviewLinksInNotes', kind: 'val', useDefault: true, value: reviewLinksInNotes, set: setReviewLinksInNotes },
    { key: 'processingSummaryInNotes', kind: 'val', useDefault: true, value: processingSummaryInNotes, set: setProcessingSummaryInNotes },
    { key: 'usePublisherAssets', kind: 'val', useDefault: true, value: usePublisherAssets, set: setUsePublisherAssets },
    { key: 'adChaptersIncludeHeld', kind: 'val', useDefault: true, value: adChaptersIncludeHeld, set: setAdChaptersIncludeHeld },
    { key: 'adChapterTitleFormat', kind: 'str', useDefault: true, value: adChapterTitleFormat, set: setAdChapterTitleFormat },
    { key: 'adChapterHeldTitleFormat', kind: 'str', useDefault: true, value: adChapterHeldTitleFormat, set: setAdChapterHeldTitleFormat },
    { key: 'adChapterResumeTitle', kind: 'str', useDefault: true, value: adChapterResumeTitle, set: setAdChapterResumeTitle },
    { key: 'adChapterMinConfidence', kind: 'val', useDefault: true, value: adChapterMinConfidence, set: setAdChapterMinConfidence },
    { key: 'maxFeedEpisodes', kind: 'val', useDefault: true, value: maxFeedEpisodes, set: setMaxFeedEpisodes },
    { key: 'podpingEnabled', kind: 'val', useDefault: true, value: podpingEnabled, set: setPodpingEnabled },
    { key: 'rssRefreshIntervalMinutes', kind: 'val', useDefault: true, literal: 15, value: rssRefreshIntervalMinutes, set: setRssRefreshIntervalMinutes },
    { key: 'adaptiveRefreshEnabled', kind: 'val', useDefault: true, literal: true, value: adaptiveRefreshEnabled, set: setAdaptiveRefreshEnabled },
    { key: 'adaptiveRefreshMaxMinutes', kind: 'val', useDefault: true, literal: 60, value: adaptiveRefreshMaxMinutes, set: setAdaptiveRefreshMaxMinutes },
    { key: 'dormantFeedDays', kind: 'val', useDefault: true, literal: 0, value: dormantFeedDays, set: setDormantFeedDays },
    // Ad detection
    { key: 'minCutConfidence', kind: 'val', useDefault: true, value: minCutConfidence, set: setMinCutConfidence },
    { key: 'minContentBetweenAdsSeconds', kind: 'val', useDefault: true, literal: 12, value: minContentBetweenAdsSeconds, set: setMinContentBetweenAdsSeconds },
    { key: 'adDetectionExcludeStartSeconds', kind: 'val', useDefault: true, literal: 0, value: adDetectionExcludeStartSeconds, set: setAdDetectionExcludeStartSeconds },
    { key: 'maxAdDurationSeconds', kind: 'val', useDefault: true, literal: 300, value: maxAdDurationSeconds, set: setMaxAdDurationSeconds },
    { key: 'maxAdDurationConfirmedSeconds', kind: 'val', useDefault: true, literal: 900, value: maxAdDurationConfirmedSeconds, set: setMaxAdDurationConfirmedSeconds },
    { key: 'maxLlmWindowAdSeconds', kind: 'val', useDefault: true, literal: 420, value: maxLlmWindowAdSeconds, set: setMaxLlmWindowAdSeconds },
    { key: 'maxUncorroboratedCutShare', kind: 'val', useDefault: true, literal: 50, value: maxUncorroboratedCutShare, set: setMaxUncorroboratedCutShare },
    { key: 'positionalPriorEnabled', kind: 'val', useDefault: true, value: positionalPriorEnabled, set: setPositionalPriorEnabled },
    { key: 'verificationMissHoldMinConfidence', kind: 'val', useDefault: true, literal: 0.6, value: verificationMissHoldMinConfidence, set: setVerificationMissHoldMinConfidence },
    { key: 'verificationMissAutocutMinConfidence', kind: 'val', useDefault: true, literal: 0, value: verificationMissAutocutMinConfidence, set: setVerificationMissAutocutMinConfidence },
    { key: 'learningMinConfidence', kind: 'val', useDefault: true, literal: 0.85, value: learningMinConfidence, set: setLearningMinConfidence },
    { key: 'learningMinConfidenceLong', kind: 'val', useDefault: true, literal: 0.92, value: learningMinConfidenceLong, set: setLearningMinConfidenceLong },
    { key: 'learningMinPatternDuration', kind: 'val', useDefault: true, literal: 15, value: learningMinPatternDuration, set: setLearningMinPatternDuration },
    { key: 'learningMaxPatternDuration', kind: 'val', useDefault: true, literal: 120, value: learningMaxPatternDuration, set: setLearningMaxPatternDuration },
    { key: 'differentialMeasuredCorrMax', kind: 'val', useDefault: true, literal: 0.6, value: differentialMeasuredCorrMax, set: setDifferentialMeasuredCorrMax },
    { key: 'differentialHoldMinSeconds', kind: 'val', useDefault: true, literal: 10, value: differentialHoldMinSeconds, set: setDifferentialHoldMinSeconds },
    { key: 'spliceVetoEnabled', kind: 'val', useDefault: true, literal: true, value: spliceVetoEnabled, set: setSpliceVetoEnabled },
    { key: 'audioAnalysisEnabled', kind: 'val', useDefault: true, literal: true, value: audioAnalysisEnabled, set: setAudioAnalysisEnabled },
    { key: 'spliceEvidenceEnabled', kind: 'val', useDefault: true, literal: true, value: spliceEvidenceEnabled, set: setSpliceEvidenceEnabled },
    { key: 'vadGapCutSpeechlessAdjacent', kind: 'val', useDefault: true, literal: false, value: vadGapCutSpeechlessAdjacent, set: setVadGapCutSpeechlessAdjacent },
    { key: 'transcriptDifferentialEnabled', kind: 'val', useDefault: true, literal: true, value: transcriptDifferentialEnabled, set: setTranscriptDifferentialEnabled },
    // Audio fingerprinting (nested `fingerprint` state)
    { key: 'fingerprintEnabled', kind: 'val', useDefault: true, literal: true, value: fingerprint.enabled, obj: 'fingerprint', prop: 'enabled' },
    { key: 'fingerprintMatchStrictness', kind: 'val', useDefault: true, literal: FINGERPRINT_FALLBACK_LIMITS.matchStrictness.default, value: fingerprint.matchStrictness, obj: 'fingerprint', prop: 'matchStrictness', ...issueOf('fingerprintMatchStrictness') },
    { key: 'fingerprintMinCoverage', kind: 'val', useDefault: true, literal: FINGERPRINT_FALLBACK_LIMITS.minCoverage.default, value: fingerprint.minCoverage, obj: 'fingerprint', prop: 'minCoverage', ...issueOf('fingerprintMinCoverage') },
    { key: 'fingerprintGapToleranceS', kind: 'val', useDefault: true, literal: FINGERPRINT_FALLBACK_LIMITS.gapToleranceS.default, value: fingerprint.gapToleranceS, obj: 'fingerprint', prop: 'gapToleranceS', ...issueOf('fingerprintGapToleranceS') },
    { key: 'fingerprintMinAdLengthS', kind: 'val', useDefault: true, literal: FINGERPRINT_FALLBACK_LIMITS.minAdLengthS.default, value: fingerprint.minAdLengthS, obj: 'fingerprint', prop: 'minAdLengthS', ...issueOf('fingerprintMinAdLengthS') },
    // Audio cue detection (nested `audioCue` state)
    { key: 'audioCueDetectionEnabled', kind: 'val', useDefault: true, value: audioCue.enabled, obj: 'audioCue', prop: 'enabled' },
    { key: 'audioCueFreqMinHz', kind: 'val', useDefault: true, value: audioCue.freqMinHz, obj: 'audioCue', prop: 'freqMinHz' },
    { key: 'audioCueFreqMaxHz', kind: 'val', useDefault: true, value: audioCue.freqMaxHz, obj: 'audioCue', prop: 'freqMaxHz' },
    { key: 'audioCueProminenceDb', kind: 'val', useDefault: true, value: audioCue.prominenceDb, obj: 'audioCue', prop: 'prominenceDb' },
    { key: 'audioCueMinConfidence', kind: 'val', useDefault: true, value: audioCue.minConfidence, obj: 'audioCue', prop: 'minConfidence' },
    { key: 'audioCueTemplateScore', kind: 'val', useDefault: true, literal: 0.75, value: audioCue.templateScore, obj: 'audioCue', prop: 'templateScore' },
    { key: 'audioCueFormantAttenDb', kind: 'val', useDefault: true, literal: 0, value: audioCue.formantAttenDb, obj: 'audioCue', prop: 'formantAttenDb' },
    { key: 'audioCueCreateFromPairs', kind: 'val', useDefault: true, literal: false, value: audioCue.createFromPairs, obj: 'audioCue', prop: 'createFromPairs' },
    { key: 'audioCueCutMatches', kind: 'val', useDefault: true, literal: false, value: audioCue.cutMatches, obj: 'audioCue', prop: 'cutMatches' },
    { key: 'audioCueSnapConfidence', kind: 'val', useDefault: true, literal: 0.8, value: audioCue.snapConfidence, obj: 'audioCue', prop: 'snapConfidence' },
    { key: 'audioCueSnapLeadSeconds', kind: 'val', useDefault: true, literal: 10, value: audioCue.snapLeadSeconds, obj: 'audioCue', prop: 'snapLeadSeconds' },
    { key: 'audioCueSnapLagSeconds', kind: 'val', useDefault: true, literal: 4, value: audioCue.snapLagSeconds, obj: 'audioCue', prop: 'snapLagSeconds' },
    { key: 'audioCueBlockReachSeconds', kind: 'val', useDefault: true, literal: 0, value: audioCue.blockReachSeconds, obj: 'audioCue', prop: 'blockReachSeconds' },
    { key: 'audioCueCaptureMinSeconds', kind: 'val', useDefault: true, literal: 0.2, value: audioCue.captureMinSeconds, obj: 'audioCue', prop: 'captureMinSeconds' },
    { key: 'audioCueCaptureMaxSeconds', kind: 'val', useDefault: true, literal: 10, value: audioCue.captureMaxSeconds, obj: 'audioCue', prop: 'captureMaxSeconds' },
    { key: 'audioCueCaptureMaxIntroSeconds', kind: 'val', useDefault: true, literal: 60, value: audioCue.captureMaxIntroSeconds, obj: 'audioCue', prop: 'captureMaxIntroSeconds' },
    { key: 'audioCueCaptureMaxOutroSeconds', kind: 'val', useDefault: true, literal: 60, value: audioCue.captureMaxOutroSeconds, obj: 'audioCue', prop: 'captureMaxOutroSeconds' },
    { key: 'audioCuePairConfidence', kind: 'val', useDefault: true, literal: 0.85, value: audioCue.pairConfidence, obj: 'audioCue', prop: 'pairConfidence' },
    { key: 'audioCuePairMinBreakSeconds', kind: 'val', useDefault: true, literal: 30, value: audioCue.pairMinBreakSeconds, obj: 'audioCue', prop: 'pairMinBreakSeconds' },
    { key: 'audioCuePairMaxBreakSeconds', kind: 'val', useDefault: true, literal: 480, value: audioCue.pairMaxBreakSeconds, obj: 'audioCue', prop: 'pairMaxBreakSeconds' },
    { key: 'audioCuePairMaxBreakFraction', kind: 'val', useDefault: true, literal: 0.5, value: audioCue.pairMaxBreakFraction, obj: 'audioCue', prop: 'pairMaxBreakFraction' },
    { key: 'silenceSnapNoiseDb', kind: 'val', useDefault: true, literal: -50, value: audioCue.silenceSnapNoiseDb, obj: 'audioCue', prop: 'silenceSnapNoiseDb' },
    { key: 'silenceSnapMinDurationSeconds', kind: 'val', useDefault: true, literal: 0.3, value: audioCue.silenceSnapMinDurationSeconds, obj: 'audioCue', prop: 'silenceSnapMinDurationSeconds' },
    { key: 'silenceSnapMaxDistanceSeconds', kind: 'val', useDefault: true, literal: 2, value: audioCue.silenceSnapMaxDistanceSeconds, obj: 'audioCue', prop: 'silenceSnapMaxDistanceSeconds' },
  ];

  // Skip re-seeding from a settings refetch while the user has unsaved edits, or an immediate-save refetch
  // (tunables/retention invalidate ['settings']) would clobber them.
  // Hydrate the form from loaded settings. The snapshot starts undefined (not `settings`) so the first render
  // after a remount with cached query data re-hydrates; otherwise the form shows the neutral placeholders
  // instead of saved values (#323). Defaults come from the backend `settings.defaults` via fieldBaseline(),
  // shared with computeChangedFields so their fallbacks cannot diverge (#234).
  const [formDirty, setFormDirty] = useState(false);
  const [settingsSnapshot, setSettingsSnapshot] = useState<typeof settings>(undefined);
  // After a save or reset lands, the refetch it triggers must re-seed the form even though formDirty is still
  // true from the pre-save edits. Otherwise clearing a prompt box and saving leaves it empty while the backend
  // serves the restored default, so hasChanges never settles (#513). State, not a ref, so the render-phase read
  // is legal. The flag is consumed on the next completed fetch (dataUpdatedAt), not on object identity:
  // structural sharing returns the same object for a deep-equal refetch, which would strand the flag true and
  // let a later refetch clobber unsaved edits.
  const [rehydratePending, setRehydratePending] = useState(false);
  const [seenSettingsUpdatedAt, setSeenSettingsUpdatedAt] = useState(0);
  const settingsJustFetched = settingsUpdatedAt !== seenSettingsUpdatedAt;
  if (settings && (settings !== settingsSnapshot || settingsJustFetched)) {
    if (settings !== settingsSnapshot) setSettingsSnapshot(settings);
    if (settingsJustFetched) setSeenSettingsUpdatedAt(settingsUpdatedAt);
    if (!formDirty || (rehydratePending && settingsJustFetched)) {
      if (rehydratePending && settingsJustFetched) setRehydratePending(false);
      // Seed every registered field from its baseline. Flat fields set
      // directly (render-phase setState, same pattern as before); nested
      // fields are collected into per-object patches and applied once.
      const patches: Record<NonNullable<FieldSpec['obj']>, Record<string, SettingScalar | undefined>> = {
        reviewer: {}, audioCue: {}, fingerprint: {}, whisperApi: {}, failoverLlm: {}, failoverWhisper: {},
      };
      for (const f of FIELDS) {
        const v = fieldBaseline(settings, f);
        if (f.set) f.set(v as never);
        else if (f.obj && f.prop) patches[f.obj][f.prop] = v;
      }
      // Spread prev so reviewer fields seeded from the separate
      // reviewerSettings query (see useSyncFromQuery above) are preserved.
      setReviewer((prev) => ({ ...prev, ...(patches.reviewer as Partial<typeof prev>) }));
      setAudioCue((prev) => ({ ...prev, ...(patches.audioCue as Partial<typeof prev>) }));
      setFingerprint((prev) => ({ ...prev, ...(patches.fingerprint as Partial<typeof prev>) }));
      setWhisperApiConfig((prev) => ({ ...prev, ...(patches.whisperApi as Partial<typeof prev>) }));
      setFailoverLlm((prev) => ({ ...prev, ...(patches.failoverLlm as Partial<typeof prev>) }));
      setFailoverWhisper((prev) => ({ ...prev, ...(patches.failoverWhisper as Partial<typeof prev>) }));
    }
  }

  // Build a payload of fields whose state differs from the loaded API value. Backend PUT handlers use
  // `if 'fieldName' in data:` guards, so omitted fields stay untouched: a Save changes one field without
  // wiping the rest, and cannot race hydration.
  const computeChangedFields = (): UpdateSettingsPayload => {
    if (!settings) return {};
    const payload: UpdateSettingsPayload = {};
    for (const f of FIELDS) {
      // Compare against the same baseline hydration seeded from; if they diverged, hasChanges would stay true and
      // Save Changes would never go away (#234).
      if (f.value !== fieldBaseline(settings, f)) {
        (payload as Record<string, SettingScalar>)[f.key] = f.value;
      }
    }
    return payload;
  };

  // The two pattern-update fields save via /settings/reviewer, not the main
  // ad-detection PUT, so they are diffed separately from computeChangedFields.
  const reviewerPatternsChanged = () => {
    if (!reviewerSettings) return false;
    return reviewer.updatePatterns !== reviewerSettings.updatePatternsFromReviewerAdjustments
      || reviewer.minTrimThreshold !== reviewerSettings.minTrimThreshold;
  };

  const hasInvalidField = FIELDS.some((f) => f.invalid);

  // Recomputed every render: ~65 scalar compares over the registry, cheap
  // enough to skip memoization. This removes the old useMemo whose
  // hand-maintained dependency list was a fourth per-field registration.
  const hasChanges = !!settings && (
    Object.keys(computeChangedFields()).length > 0
    || reviewerPatternsChanged()
    || (podcastIndexApiKey !== '' && podcastIndexApiSecret !== '')
  );

  // Mirror hasChanges into render-readable state so the hydration guard above
  // (which runs before hasChanges is defined) skips re-seeding while dirty.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { setFormDirty(hasChanges); }, [hasChanges]);
  useUnsavedChanges(hasChanges || podcastIndexApiKey !== '' || podcastIndexApiSecret !== ''
    || (!!retention && (retentionDays !== (retention.retentionDays || 30)
      || originalRetentionDays !== (retention.originalRetentionDays ?? retention.retentionDays ?? 30)
      || retentionEnabled !== retention.enabled
      || unfetchedRetentionDays !== (retention.unfetchedRetentionDays ?? 0)
      || fetchedRetentionGraceDays !== (retention.fetchedRetentionGraceDays ?? 3)))
    || (!!processingTimeouts && (softTimeoutMinutes !== Math.round(processingTimeouts.softTimeoutSeconds / 60)
      || hardTimeoutMinutes !== Math.round(processingTimeouts.hardTimeoutSeconds / 60))));

  // An endpoint change moves in-flight work to a different account, so the save carries the operator's decision
  // about that work. A provider type selection moves nothing: a job keeps the type it started with.
  const changedFields = computeChangedFields();
  const providerIdentityHasUnsavedChanges = [
    'llmProvider', 'openaiBaseUrl', 'systemoneBaseUrl', 'secondaryProviderEnabled',
    'secondaryProvider', 'secondaryProviderBaseUrl', 'detectionProvider',
  ].some((key) => key in changedFields);
  // False only in the first render pass, which React discards while the form hydrates; the empty form must not read as changed.
  const formHydrated = settings !== undefined && settings === settingsSnapshot;
  const pendingFor = (keys: string[]): PendingAccountChange => Object.fromEntries(
    keys.filter((key) => formHydrated && key in changedFields).map((key) => [key, String(changedFields[key as keyof typeof changedFields] ?? '')]));
  // The preflight asks the server which runs the pending values strand; the form holds no rule about it. Debounced
  // so a keystroke does not refetch, and the same debounced values key the lookup at save time.
  const rawPrimary = pendingFor(['openaiBaseUrl', 'systemoneBaseUrl']);
  const rawSecondary = pendingFor(['secondaryProvider', 'secondaryProviderBaseUrl']);
  const debouncedPrimary = useDebouncedValue(JSON.stringify(rawPrimary), ACCOUNT_PREFLIGHT_DEBOUNCE_MS);
  const debouncedSecondary = useDebouncedValue(JSON.stringify(rawSecondary), ACCOUNT_PREFLIGHT_DEBOUNCE_MS);
  const primaryPending = useMemo<PendingAccountChange>(() => JSON.parse(debouncedPrimary), [debouncedPrimary]);
  const secondaryPending = useMemo<PendingAccountChange>(() => JSON.parse(debouncedSecondary), [debouncedSecondary]);
  // A reverted or saved edit closes the dialog at once; a new one waits for the debounce.
  const primaryAccountChanged = Object.keys(rawPrimary).length > 0 && Object.keys(primaryPending).length > 0;
  const secondaryAccountChanged = secondaryProviderEnabled
    && Object.keys(rawSecondary).length > 0 && Object.keys(secondaryPending).length > 0;

  const updateMutation = useMutation({
    mutationFn: async () => {
      if (!settings) throw new Error('Settings not loaded yet');
      setAccountNote(null);
      const payload = computeChangedFields();
      if (podcastIndexApiKey) payload.podcastIndexApiKey = podcastIndexApiKey;
      if (podcastIndexApiSecret) payload.podcastIndexApiSecret = podcastIndexApiSecret;
      // Cancel goes only to the slots whose dialog listed runs for this exact change and where the operator chose
      // it. Everything else is requeued, the server default, so no run is cancelled unseen.
      const cancelIds = cancelRunIds([
        { slot: SLOT_PRIMARY, changed: primaryAccountChanged,
          runs: queryClient.getQueryData<AffectedRuns>(affectedRunsKey(SLOT_PRIMARY, primaryPending)),
          action: affectedRunsActions[SLOT_PRIMARY] },
        { slot: SLOT_SECONDARY, changed: secondaryAccountChanged,
          runs: queryClient.getQueryData<AffectedRuns>(affectedRunsKey(SLOT_SECONDARY, secondaryPending)),
          action: affectedRunsActions[SLOT_SECONDARY] },
      ]);
      if (cancelIds.length > 0) {
        payload.affectedRunsAction = 'cancel';
        payload.affectedRunsCancelIds = cancelIds;
      }

      const tasks: Promise<unknown>[] = [];
      // Skip a PUT with an empty payload (e.g. only the reviewer-pattern
      // fields are dirty) to avoid a no-op request.
      let result: UpdateSettingsResult | undefined;
      if (Object.keys(payload).length > 0) tasks.push(updateSettings(payload).then((r) => { result = r; }));
      if (reviewerPatternsChanged()) {
        tasks.push(updateReviewerSettings({
          updatePatternsFromReviewerAdjustments: reviewer.updatePatterns,
          minTrimThreshold: reviewer.minTrimThreshold,
        }));
      }
      await Promise.all(tasks);
      return { payload, result };
    },
    onSuccess: ({ payload, result }) => {
      setAffectedRunsActions({ primary: 'requeue', secondary: 'requeue' });
      setAccountNote(accountChangeNote(result?.affectedRuns));
      setPodcastIndexApiKey('');
      setPodcastIndexApiSecret('');
      // Force a re-seed only when needed: a cleared ('') string field comes back as the restored default, so
      // without it the box stays empty and hasChanges never settles (#513). Other saves round-trip their own
      // values, and skipping the forced re-seed preserves edits typed while the PUT was in flight. onSuccess
      // (not onSettled) so a failed save cannot revert typing while the error banner shows.
      if (Object.values(payload).some((v) => v === '')) {
        setRehydratePending(true);
      }
    },
    // onSettled (not onSuccess) so a partial failure across the two writes
    // still refetches server truth instead of leaving stale query data next
    // to a write that did land.
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['affected-runs'] });
      queryClient.invalidateQueries({ queryKey: ['models'] });
      queryClient.invalidateQueries({ queryKey: ['reviewerSettings'] });
      queryClient.invalidateQueries({ queryKey: ['whisperCapacity'] });
      // A provider or base URL change lifts a rate-limit hold server-side.
      queryClient.invalidateQueries({ queryKey: ['rateLimitHold'] });
      // Disabling a failover clears its active state server-side.
      queryClient.invalidateQueries({ queryKey: failoverQueryKey });
    },
  });

  // Failover keys save through the main PUT, like Provider B's. The account's
  // unsaved type and URL go with the key so the key and endpoint never split.
  const saveFailoverKey = async (
    payload: UpdateSettingsPayload,
    coPersist: Array<keyof UpdateSettingsPayload> = [],
  ) => {
    const changed = computeChangedFields();
    for (const key of coPersist) {
      if (key in changed) (payload as Record<string, unknown>)[key] = changed[key];
    }
    await updateSettings(payload);
    queryClient.invalidateQueries({ queryKey: ['settings'] });
    queryClient.invalidateQueries({ queryKey: failoverQueryKey });
    await queryClient.invalidateQueries({
      queryKey: ['models'],
      predicate: (q) => q.queryKey[2] === 'failover',
    });
  };

  // Single-field tunable saves (e.g. Ollama context window) commit immediately.
  const tunableMutation = useMutation({
    mutationFn: (payload: UpdateSettingsPayload) => updateSettings(payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  // The LLM Tunables section batches all its field edits behind one explicit
  // Save button; its own mutation keeps the Saving/Saved state scoped to that
  // section rather than flashing on unrelated single-field saves.
  const stageTunablesMutation = useMutation({
    mutationFn: (payload: UpdateSettingsPayload) => updateSettings(payload),
    // onSettled (not onSuccess): the PUT applies fields in phases and commits
    // each as it goes, so a 400 on a later field can still leave an earlier one
    // written. Re-hydrate on both outcomes so the section reflects what landed.
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  // Chapter density fields save from the Transcripts & Chapters card; a
  // separate mutation keeps its Saving/Saved state out of the LLM Tunables
  // section (and vice versa).
  const chapterGeometryMutation = useMutation({
    mutationFn: (payload: UpdateSettingsPayload) => updateSettings(payload),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  const stagesRefresh = useModelsRefresh([
    { provider: effectiveDetectionProvider, slot: detectionSlot },
    { provider: effectiveVerificationProvider, slot: verificationSlot },
    { provider: effectiveChaptersProvider, slot: chaptersSlot },
    // same_as_pass borrows detection's catalog, which is already listed above.
    ...(effectiveReviewProvider ? [{ provider: effectiveReviewProvider, slot: reviewSlot }] : []),
  ]);

  const modelPricingMutation = useMutation({
    mutationFn: ({ modelId, override }: {
      modelId: string;
      override: ModelPricingOverride | null;
    }) => updateSettings({ modelPricingOverrides: { [modelId]: override } }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['models'] });
    },
  });

  const refreshArtworkMutation = useMutation({
    mutationFn: refreshAllArtwork,
  });

  const resetMutation = useMutation({
    mutationFn: resetSettings,
    onSuccess: () => {
      setRehydratePending(true);
      queryClient.invalidateQueries({ queryKey: ['settings'] });
      queryClient.invalidateQueries({ queryKey: ['models'] });
    },
  });

  const resetPromptsMutation = useMutation({
    mutationFn: resetPrompts,
    onSuccess: () => {
      setRehydratePending(true);
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  // Per-prompt reset (issue #626), same re-seed contract as resetPromptsMutation above.
  const resetPromptMutation = useMutation({
    mutationFn: (name: PromptName) => resetPrompt(name),
    onSuccess: () => {
      setRehydratePending(true);
      queryClient.invalidateQueries({ queryKey: ['settings'] });
    },
  });

  const pageRef = useRef<HTMLDivElement>(null);
  const [categoryCounts, setCategoryCounts] = useState(() => countSectionsByCategory(document));
  // Counts come from the rendered section cards, so adding or moving one cannot leave a stale number.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {
    if (!pageRef.current) return;
    const next = countSectionsByCategory(pageRef.current);
    setCategoryCounts((prev) => (SETTINGS_CATEGORIES.every((c) => prev[c.id] === next[c.id]) ? prev : next));
  });

  const cleanupMutation = useMutation({
    mutationFn: runCleanup,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['status'] });
    },
  });

  if (settingsLoading) {
    return (
      <div className="max-w-3xl lg:max-w-5xl mx-auto pb-20">
        <div className={pageHeader}><h1 className={pageTitle}>Settings</h1></div>
        <SkeletonRows count={6} />
      </div>
    );
  }

  if (!settings) {
    return <div className="max-w-3xl lg:max-w-5xl mx-auto">
      <div className={pageHeader}><h1 className={pageTitle}>Settings</h1></div>
      <QueryError title="Settings are unavailable. Your saved values could not be loaded." onRetry={() => void retrySettings()} retrying={settingsFetching} />
    </div>;
  }

  const isSearching = searchMatches !== null;

  return (
    <div ref={pageRef} className="max-w-3xl lg:max-w-5xl mx-auto space-y-4 pb-20">
      {settingsFailed && <QueryError title="Settings could not be refreshed. Showing the last loaded values." onRetry={() => void retrySettings()} retrying={settingsFetching} />}
      <div className="mb-6">
        <div className="flex items-center justify-between gap-3">
          <h1 className={pageTitle}>Settings</h1>
          <div className="flex items-center gap-3 shrink-0">
            <a
              href="https://minuspod.app/docs/"
              target="_blank"
              rel="noopener noreferrer"
              className={docsLink}
            >
              <BookOpen className="w-4 h-4" aria-hidden="true" />
              Docs
            </a>
            <a
              {...apiDocsLink}
              className={docsLink}
            >
              <FileText className="w-4 h-4" aria-hidden="true" />
              API docs
            </a>
          </div>
        </div>
        <p className={pageDescription}>
          Configure ad detection prompts and system settings.
        </p>
      </div>

      <p className="text-sm text-muted-foreground">Changes save from the Save changes bar, except sections with their own Save or Apply button. Appearance applies immediately.</p>

      <SystemStatusSection
        status={status}
        statusLoading={statusLoading}
        whatsNewOnUpgrade={whatsNewOnUpgrade}
        onWhatsNewOnUpgradeChange={setWhatsNewOnUpgrade}
      />

      {/* Settings search: filters the configurable sections below by matching a
          section's title or any of its setting labels (client-side, no backend). */}
      <SettingsSectionTargetContext.Provider value={sectionTarget}>
      <SearchableSectionGroup
        onMatchKeysChange={setSearchMatches}
        revealKey={sectionTarget?.seq}
        placeholder="Search settings..."
        ariaLabel="Search settings"
        clearLabel="Clear settings search"
      >
      <nav
        aria-label="Settings categories"
        className={`flex flex-wrap gap-1.5 lg:hidden ${isSearching ? 'hidden' : ''}`}
      >
        {SETTINGS_CATEGORIES.map((cat) => {
          const active = activeCategory === cat.id;
          return (
            <button
              key={cat.id}
              type="button"
              aria-current={active ? 'true' : undefined}
              onClick={() => setActiveCategory(cat.id)}
              className={`${touchTarget} px-3 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                active
                  ? 'bg-primary text-primary-foreground border-primary font-semibold'
                  : 'bg-card text-muted-foreground border-border hover:text-foreground'
              } ${focusRing}`}
            >
              {cat.label} ({categoryCounts[cat.id]})
            </button>
          );
        })}
      </nav>

      <div className={isSearching ? 'space-y-4' : 'lg:grid lg:grid-cols-[13.5rem_minmax(0,1fr)] lg:gap-6 lg:items-start'}>
        <nav
          aria-label="Settings categories"
          className={`hidden ${isSearching ? '' : 'lg:block lg:sticky lg:top-[calc(var(--status-bar-height,0px)+5rem)]'} bg-card border border-border rounded-lg p-2 space-y-1`}
        >
          {SETTINGS_CATEGORIES.map((cat) => {
            const active = activeCategory === cat.id;
            return (
              <button
                key={cat.id}
                type="button"
                aria-current={active ? 'true' : undefined}
                onClick={() => setActiveCategory(cat.id)}
                className={`w-full flex items-center justify-between gap-2 px-3 py-2 rounded-md text-sm transition-colors text-left ${
                  active
                    ? 'bg-primary text-primary-foreground font-semibold'
                    : 'text-muted-foreground hover:bg-accent hover:text-foreground font-medium'
                } ${focusRing}`}
              >
                <span className="truncate">{cat.label}</span>
                <span
                  className={`text-xs px-2 py-0.5 rounded-full tabular-nums shrink-0 ${
                    active ? 'bg-background/25 text-primary-foreground' : 'bg-secondary text-foreground'
                  }`}
                >
                  {categoryCounts[cat.id]}
                </span>
              </button>
            );
          })}
        </nav>

        <div className="space-y-4 min-w-0">
      <SettingsCategoryPanel category="general" activeCategory={activeCategory}>
      <SettingsGroupHeader title="Appearance" />

      <AppearanceSection />

      <DateTimeSection />

      <SettingsGroupHeader title="Podcast discovery" />

      <div>
        <PodcastIndexSection
          searchProvider={podcastSearchProvider}
          onSearchProviderChange={setPodcastSearchProvider}
          podcastIndexApiKeyConfigured={settings?.podcastIndexApiKeyConfigured}
          podcastIndexApiKey={podcastIndexApiKey}
          podcastIndexApiSecret={podcastIndexApiSecret}
          onApiKeyChange={setPodcastIndexApiKey}
          onApiSecretChange={setPodcastIndexApiSecret}
          onConnectionTest={testPodcastIndex}
        />
      </div>

      <div>
        <YouTubeSection />
      </div>

      <SettingsGroupHeader title="Feeds and processing" />

      <GlobalDefaultsSection
        autoProcessEnabled={autoProcessEnabled}
        onAutoProcessEnabledChange={setAutoProcessEnabled}
        autoProcessMaxAgeHours={autoProcessMaxAgeHours}
        onAutoProcessMaxAgeHoursChange={setAutoProcessMaxAgeHours}
        feedAddBackfillCount={feedAddBackfillCount}
        onFeedAddBackfillCountChange={setFeedAddBackfillCount}
        dormantFeedDays={dormantFeedDays}
        onDormantFeedDaysChange={setDormantFeedDays}
        rssRefreshIntervalMinutes={rssRefreshIntervalMinutes}
        onRssRefreshIntervalMinutesChange={setRssRefreshIntervalMinutes}
        adaptiveRefreshEnabled={adaptiveRefreshEnabled}
        onAdaptiveRefreshEnabledChange={setAdaptiveRefreshEnabled}
        adaptiveRefreshMaxMinutes={adaptiveRefreshMaxMinutes}
        onAdaptiveRefreshMaxMinutesChange={setAdaptiveRefreshMaxMinutes}
        podpingEnabled={podpingEnabled}
        onPodpingEnabledChange={setPodpingEnabled}
        maxFeedEpisodes={maxFeedEpisodes}
        onMaxFeedEpisodesChange={setMaxFeedEpisodes}
        onlyExposeProcessedDefault={onlyExposeProcessedDefault}
        onOnlyExposeProcessedDefaultChange={setOnlyExposeProcessedDefault}
        feedItunesBlock={feedItunesBlock}
        onFeedItunesBlockChange={setFeedItunesBlock}
        requireManualApprovalDefault={requireManualApprovalDefault}
        onRequireManualApprovalDefaultChange={setRequireManualApprovalDefault}
        preciseCutEdges={preciseCutEdges}
        onPreciseCutEdgesChange={setPreciseCutEdges}
        cutEdgePauseDropDb={cutEdgePauseDropDb}
        onCutEdgePauseDropDbChange={setCutEdgePauseDropDb}
        cutEdgeCrossfadeMs={cutEdgeCrossfadeMs}
        onCutEdgeCrossfadeMsChange={setCutEdgeCrossfadeMs}
        heldWidenSeconds={heldWidenSeconds}
        onHeldWidenSecondsChange={setHeldWidenSeconds}
        lowAdYieldAction={lowAdYieldAction}
        onLowAdYieldActionChange={setLowAdYieldAction}
        reprocessCorrectionsPolicy={(settings?.reprocessCorrectionsPolicy?.value ?? settings?.defaults?.reprocessCorrectionsPolicy ?? 'keep') as ReprocessCorrectionsPolicy}
        onReprocessCorrectionsPolicyChange={(v) => tunableMutation.mutate({ reprocessCorrectionsPolicy: v })}
        episodeLogRetentionDays={episodeLogRetentionDays}
        onEpisodeLogRetentionDaysChange={setEpisodeLogRetentionDays}
        episodeLogLevel={episodeLogLevel}
        onEpisodeLogLevelChange={setEpisodeLogLevel}
        textRecurrenceHints={settings?.textRecurrenceHints?.value ?? settings?.defaults?.textRecurrenceHints ?? false}
        onTextRecurrenceHintsChange={(v) => tunableMutation.mutate({ textRecurrenceHints: v })}
        differentialFetchMode={(settings?.differentialFetchMode?.value ?? settings?.defaults?.differentialFetchMode ?? 'auto') as 'auto' | 'on' | 'off'}
        onDifferentialFetchModeChange={(v) => tunableMutation.mutate({ differentialFetchMode: v })}
      />

      <StreamingSettingsSection
        streamJitEnabled={streamJitEnabled}
        onStreamJitEnabledChange={setStreamJitEnabled}
        streamFollowupEnabled={streamFollowupEnabled}
        onStreamFollowupEnabledChange={setStreamFollowupEnabled}
        streamFirstChunkSeconds={streamFirstChunkSeconds}
        onStreamFirstChunkSecondsChange={setStreamFirstChunkSeconds}
        streamBitrate={streamBitrate}
        onStreamBitrateChange={setStreamBitrate}
        streamChunkSeconds={streamChunkSeconds}
        onStreamChunkSecondsChange={setStreamChunkSeconds}
        streamSlots={streamSlots}
        onStreamSlotsChange={setStreamSlots}
        streamHoldsPerWorker={streamHoldsPerWorker}
        onStreamHoldsPerWorkerChange={setStreamHoldsPerWorker}
        episodeStreamPlayerEnabled={episodeStreamPlayerEnabled}
        onEpisodeStreamPlayerEnabledChange={setEpisodeStreamPlayerEnabled}
        tabActive={activeCategory === 'general' || searchMatches !== null}
        onFieldIssue={reportFieldIssue}
      />

      <SettingsGroupHeader title="Integrations" />

      <GpodderSyncSection />
      <AudiobookshelfSyncSection />
      </SettingsCategoryPanel>

      <SettingsCategoryPanel category="ai" activeCategory={activeCategory}>
      <SettingsGroupHeader title="AI and processing" />

      {providersError && (
        <p className="text-sm text-destructive mb-2">Could not load provider status: {providersError}</p>
      )}

      <LLMProviderSection
        llmProvider={llmProvider}
        openaiBaseUrl={openaiBaseUrl}
        systemoneBaseUrl={systemoneBaseUrl}
        pricingSourceMode={pricingSourceMode}
        onProviderChange={handlePrimaryProviderChange}
        onBaseUrlChange={(url) => handleAccountBaseUrlChange(SLOT_PRIMARY, url)}
        onSystemOneBaseUrlChange={handleSystemOneBaseUrlChange}
        onPricingSourceModeChange={setPricingSourceMode}
        providersState={providersState}
        onProviderKeySave={handleProviderKeySave}
        onProviderKeyClear={handleProviderKeyClear}
        onProviderKeyTest={handleProviderKeyTest}
        onProviderHeadersChange={handleProviderHeadersChange}
        onConnectionTest={testLlmConnection}
        ollamaNumCtx={settings?.stageTunables?.ollamaNumCtx}
        onOllamaNumCtxUpdate={(payload) => tunableMutation.mutate(payload)}
        llmJsonSchemaEnabled={settings?.llmJsonSchemaEnabled?.value ?? settings?.defaults?.llmJsonSchemaEnabled ?? false}
        onLlmJsonSchemaEnabledChange={(v) => tunableMutation.mutate({ llmJsonSchemaEnabled: v })}
        secondaryProviderEnabled={secondaryProviderEnabled}
        onSecondaryProviderEnabledChange={handleSecondaryProviderEnabledChange}
        secondaryProvider={secondaryProvider}
        onSecondaryProviderChange={handleSecondaryProviderChange}
        secondaryProviderBaseUrl={secondaryProviderBaseUrl}
        onSecondaryProviderBaseUrlChange={(url) => handleAccountBaseUrlChange(SLOT_SECONDARY, url)}
        secondaryProviderApiKeyConfigured={settings?.secondaryProviderApiKeyConfigured ?? false}
        onSecondaryProviderKeySave={handleSecondaryProviderKeySave}
        onSecondaryProviderKeyClear={handleSecondaryProviderKeyClear}
        secondaryProviderHeaderNames={settings?.secondaryProviderHeaderNames ?? []}
        onSecondaryProviderHeadersChange={handleSecondaryProviderHeadersChange}
        onSecondaryConnectionTest={testSecondaryProviderConnection}
        providerRequestsPerMin={providerRequestsPerMin}
        onProviderRequestsPerMinChange={setProviderRequestsPerMin}
        providerRequestsPerDay={providerRequestsPerDay}
        onProviderRequestsPerDayChange={setProviderRequestsPerDay}
        providerRequestsPerDayResetTimezone={providerRequestsPerDayResetTimezone}
        onProviderRequestsPerDayResetTimezoneChange={setProviderRequestsPerDayResetTimezone}
        secondaryProviderRequestsPerMin={secondaryProviderRequestsPerMin}
        onSecondaryProviderRequestsPerMinChange={setSecondaryProviderRequestsPerMin}
        secondaryProviderRequestsPerDay={secondaryProviderRequestsPerDay}
        onSecondaryProviderRequestsPerDayChange={setSecondaryProviderRequestsPerDay}
        secondaryProviderRequestsPerDayResetTimezone={secondaryProviderRequestsPerDayResetTimezone}
        onSecondaryProviderRequestsPerDayResetTimezoneChange={setSecondaryProviderRequestsPerDayResetTimezone}
        providerTokensPerMin={providerTokensPerMin}
        onProviderTokensPerMinChange={setProviderTokensPerMin}
        providerATimeoutSeconds={providerATimeoutSeconds}
        onProviderATimeoutSecondsChange={setProviderATimeoutSeconds}
        providerAMaxRetries={providerAMaxRetries}
        onProviderAMaxRetriesChange={setProviderAMaxRetries}
        providerBTimeoutSeconds={providerBTimeoutSeconds}
        onProviderBTimeoutSecondsChange={setProviderBTimeoutSeconds}
        providerBMaxRetries={providerBMaxRetries}
        onProviderBMaxRetriesChange={setProviderBMaxRetries}
        primaryAccountChanged={primaryAccountChanged}
        secondaryAccountChanged={secondaryAccountChanged}
        primaryPending={primaryPending}
        secondaryPending={secondaryPending}
        affectedRunsActions={affectedRunsActions}
        onAffectedRunsActionChange={setAffectedRunsAction}
        accountNote={accountNote}
        onDismissAccountNote={() => setAccountNote(null)}
        secondaryProviderTokensPerMin={secondaryProviderTokensPerMin}
        onSecondaryProviderTokensPerMinChange={setSecondaryProviderTokensPerMin}
      />

      <AIModelsSection
        detectionCatalog={detectionCatalog}
        verificationCatalog={verificationCatalog}
        chaptersCatalog={chaptersCatalog}
        modelsRefresh={stagesRefresh}
        review={{
          enabled: reviewer.enabled,
          provider: reviewer.provider,
          model: reviewer.model,
          catalog: reviewCatalog,
          onProviderChange: (slot) => handleReviewerChange({ ...reviewer, provider: slot }),
          onModelChange: (model) => setReviewer((prev) => ({ ...prev, model })),
          calibrationOnChange: reviewer.calibrationOnChange,
          onCalibrationOnChangeChange: (calibrationOnChange) => setReviewer((prev) => ({ ...prev, calibrationOnChange })),
          primaryIsSystemOne: isSystemOneRoute(llmProvider, ''),
          secondaryIsSystemOne: isSystemOneRoute(secondaryProvider, ''),
        }}
        selectedModel={selectedModel}
        verificationModel={verificationModel}
        chaptersModel={chaptersModel}
        onSelectedModelChange={setSelectedModel}
        onVerificationModelChange={setVerificationModel}
        onChaptersModelChange={setChaptersModel}
        detectionProvider={detectionProvider}
        verificationProvider={verificationProvider}
        chaptersProvider={chaptersProvider}
        effectiveChaptersProvider={effectiveChaptersProvider}
        onDetectionProviderChange={(slot) => changeStageRoute('detection', slot)}
        onVerificationProviderChange={(slot) => changeStageRoute('verification', slot)}
        onChaptersProviderChange={(slot) => changeStageRoute('chapters', slot)}
        secondaryProviderEnabled={secondaryProviderEnabled}
        modelPricingOverrides={settings?.modelPricingOverrides?.value ?? {}}
        pricingModelIds={pricingModelIds}
        onPricingOverrideUpdate={(modelId, override) =>
          modelPricingMutation.mutateAsync({ modelId, override })}
        pricingOverrideSavingModel={
          modelPricingMutation.isPending ? modelPricingMutation.variables?.modelId ?? null : null
        }
      />

      <FailoverSection
        storageKey={FAILOVER_STORAGE_KEY}
        onToggle={setFailoverOpen}
        overview={failoverOverview}
        overviewLoading={failoverOverviewLoading}
        onTrigger={(target) => failoverAction.mutate({ kind: 'trigger', target })}
        onCancel={(target) => failoverAction.mutate({ kind: 'cancel', target })}
        onProbeNow={() => failoverAction.mutate({ kind: 'probe' })}
        actionPending={failoverAction.isPending}
        probePending={failoverAction.isPending && failoverAction.variables?.kind === 'probe'}
        actionError={failoverAction.error ? getErrorMessage(failoverAction.error, 'Could not run failover action.') : null}
        probeIntervalMinutes={failoverProbeIntervalMinutes}
        onProbeIntervalChange={setFailoverProbeIntervalMinutes}
        recoveryProbes={failoverRecoveryProbes}
        onRecoveryProbesChange={setFailoverRecoveryProbes}
        llm={{ ...failoverLlm, apiKeyConfigured: settings?.failoverLlmApiKeyConfigured ?? false, headerNames: settings?.failoverLlmHeaderNames ?? [] }}
        onLlmChange={(patch) => setFailoverLlm((prev) => ({ ...prev, ...patch }))}
        onLlmApiKeySave={(apiKey) => saveFailoverKey(
          { failoverLlmApiKey: apiKey }, FAILOVER_LLM_DESTINATION,
        )}
        onLlmApiKeyClear={() => saveFailoverKey({ failoverLlmApiKey: '' })}
        onLlmHeadersChange={(headers) => saveFailoverKey({ failoverLlmHeaders: headers }, FAILOVER_LLM_DESTINATION)}
        failoverCatalog={failoverCatalog}
        whisper={{ ...failoverWhisper, apiKeyConfigured: settings?.failoverWhisperApiKeyConfigured ?? false, headerNames: settings?.failoverWhisperHeaderNames ?? [] }}
        activeWhisperMaxAttempts={whisperMaxAttempts}
        onWhisperChange={(patch) => setFailoverWhisper((prev) => ({ ...prev, ...patch }))}
        onWhisperApiKeySave={(apiKey) => saveFailoverKey(
          { failoverWhisperApiKey: apiKey }, FAILOVER_WHISPER_DESTINATION,
        )}
        onWhisperApiKeyClear={() => saveFailoverKey({ failoverWhisperApiKey: '' })}
        onWhisperHeadersChange={(headers) => saveFailoverKey({ failoverWhisperHeaders: headers }, FAILOVER_WHISPER_DESTINATION)}
        skipFlacCompression={skipFlacCompression}
        cryptoReady={providersState?.cryptoReady ?? false}
        availability={whisperBackendAvailability}
      />

      {settings?.stageTunables && settings?.stageTunableDefaults && (
        <StageTunablesSection
          tunables={settings.stageTunables}
          defaults={settings.stageTunableDefaults}
          llmProvider={llmProvider}
          // StageTunablesSection expects a provider type (or '' to inherit), not the slot stored in these settings.
          // Resolve each stage's slot to its type first (see the effective*Provider block above, which mirrors
          // llm_route.py).
          detectionProvider={effectiveDetectionProvider}
          verificationProvider={effectiveVerificationProvider}
          chaptersProvider={effectiveChaptersProvider}
          reviewProvider={effectiveReviewProvider ?? ''}
          detectionModel={selectedModel}
          verificationModel={effectiveVerificationModel}
          chaptersModel={effectiveChaptersModel}
          reviewModels={reviewModels}
          reviewRoutes={reviewProviders.map((provider, index) => ({ provider, model: reviewModels[index] }))}
          onSave={(payload) => stageTunablesMutation.mutate(payload)}
          saveIsPending={stageTunablesMutation.isPending}
          saveIsSuccess={stageTunablesMutation.isSuccess}
          saveError={stageTunablesMutation.error ? (stageTunablesMutation.error as Error).message : null}
          parallelWindows={settings.adDetectionParallelWindows?.value ?? settings.defaults?.adDetectionParallelWindows ?? 4}
          parallelWindowsDefault={settings.defaults?.adDetectionParallelWindows ?? 4}
          failedWindowRatio={settings.adDetectionMaxFailedWindowRatio?.value ?? settings.defaults?.adDetectionMaxFailedWindowRatio ?? 0.25}
          failedWindowRatioDefault={settings.defaults?.adDetectionMaxFailedWindowRatio ?? 0.25}
          omitTemperature={settings.omitTemperature?.value ?? settings.defaults?.omitTemperature ?? false}
          reasoningFallbackLevel={settings.reasoningFallbackLevel.value}
          reasoningFallbackLevelDefault={settings.defaults.reasoningFallbackLevel}
        />
      )}

      {hasAllSystemOneProfiles(settings) && (
        <SystemOneTunablesSection
          connections={{ primary: llmProvider, secondary: secondaryProvider }}
          profiles={settings.systemOneTunables}
          defaults={settings.systemOneTunableDefaults}
          isDefault={settings.systemOneTunablesIsDefault}
          onSave={(payload) => tunableMutation.mutateAsync(payload)}
          pending={tunableMutation.isPending}
          error={tunableMutation.error ? (tunableMutation.error as Error).message : null}
        />
      )}

      <TranscriptionSection
        limits={transcriptionLimits}
        whisperModel={whisperModel}
        whisperModels={whisperModels}
        onWhisperModelChange={setWhisperModel}
        whisperBackend={whisperBackend}
        onWhisperBackendChange={setWhisperBackend}
        apiConfig={whisperApiConfig}
        onApiConfigChange={(field, value) =>
          setWhisperApiConfig(prev => ({ ...prev, [field]: value }))
        }
        providersState={providersState}
        onProviderKeySave={handleProviderKeySave}
        onProviderKeyClear={handleProviderKeyClear}
        onProviderKeyTest={handleProviderKeyTest}
        onProviderHeadersChange={handleProviderHeadersChange}
        onConnectionTest={testWhisperConnection}
        whisperLanguage={whisperLanguage}
        onWhisperLanguageChange={setWhisperLanguage}
        whisperDevice={whisperDevice}
        onWhisperDeviceChange={setWhisperDevice}
        whisperDeviceCudaAvailable={settings?.whisperDeviceCudaAvailable ?? false}
        availability={whisperBackendAvailability}
        whisperComputeType={whisperComputeType}
        onWhisperComputeTypeChange={setWhisperComputeType}
        localModelIdleUnloadSeconds={localModelIdleUnloadSeconds}
        onLocalModelIdleUnloadSecondsChange={setLocalModelIdleUnloadSeconds}
        transcribeMaxChunkSeconds={transcribeMaxChunkSeconds}
        onTranscribeMaxChunkSecondsChange={setTranscribeMaxChunkSeconds}
        transcribeConcurrentChunks={transcribeConcurrentChunks}
        onTranscribeConcurrentChunksChange={setTranscribeConcurrentChunks}
        skipSecondPass={settings?.skipSecondPass?.value ?? settings?.defaults?.skipSecondPass ?? false}
        onSkipSecondPassChange={(v) => tunableMutation.mutate({ skipSecondPass: v })}
        whisperCpuThreads={whisperCpuThreads}
        onWhisperCpuThreadsChange={setWhisperCpuThreads}
        whisperCpuThreadsApplies={settings?.whisperCpuThreadsApplies ?? false}
        gpuTranscribeMaxConcurrent={gpuTranscribeMaxConcurrent}
        onGpuTranscribeMaxConcurrentChange={setGpuTranscribeMaxConcurrent}
        gpuTranscribeMaxConcurrentApplies={settings?.gpuTranscribeMaxConcurrentApplies ?? false}
        tailRetranscribeMinSeconds={tailRetranscribeMinSeconds}
        onTailRetranscribeMinSecondsChange={setTailRetranscribeMinSeconds}
        tailRetranscribeMaxSeconds={tailRetranscribeMaxSeconds}
        onTailRetranscribeMaxSecondsChange={setTailRetranscribeMaxSeconds}
        parakeetCpuWorkers={parakeetCpuWorkers}
        onParakeetCpuWorkersChange={setParakeetCpuWorkers}
        parakeetCpuWorkersApplies={settings?.parakeetCpuWorkersApplies ?? false}
        parakeetQuantization={parakeetQuantization}
        onParakeetQuantizationChange={setParakeetQuantization}
        transcribeChunkOverlapSeconds={transcribeChunkOverlapSeconds}
        whisperApiTimeoutSeconds={whisperApiTimeoutSeconds}
        onWhisperApiTimeoutSecondsChange={setWhisperApiTimeoutSeconds}
        whisperMaxAttempts={whisperMaxAttempts}
        onWhisperMaxAttemptsChange={setWhisperMaxAttempts}
        onTranscribeChunkOverlapSecondsChange={setTranscribeChunkOverlapSeconds}
        skipFlacCompression={skipFlacCompression}
        onSkipFlacCompressionChange={setSkipFlacCompression}
        transcribeRawApiChunks={transcribeRawApiChunks}
        onTranscribeRawApiChunksChange={setTranscribeRawApiChunks}
        whisperPoolEnabled={whisperPoolEnabled}
        onWhisperPoolEnabledChange={setWhisperPoolEnabled}
        whisperPoolMaxRequests={whisperPoolMaxRequests}
        onWhisperPoolMaxRequestsChange={setWhisperPoolMaxRequests}
        whisperPoolMaxEpisodes={whisperPoolMaxEpisodes}
        onWhisperPoolMaxEpisodesChange={setWhisperPoolMaxEpisodes}
        softTimeoutMinutes={softTimeoutMinutes}
        hardTimeoutMinutes={hardTimeoutMinutes}
        softMinMinutes={processingTimeouts ? Math.max(1, Math.ceil(processingTimeouts.limits.softMin / 60)) : 5}
        hardMaxMinutes={processingTimeouts ? Math.floor(processingTimeouts.limits.hardMax / 60) : 1440}
        onSoftTimeoutChange={setSoftTimeoutMinutes}
        onHardTimeoutChange={setHardTimeoutMinutes}
        onTimeoutsSave={() => processingTimeoutsMutation.mutate({
          soft: softTimeoutMinutes * 60,
          hard: hardTimeoutMinutes * 60,
        })}
        timeoutsSaveIsPending={processingTimeoutsMutation.isPending}
        timeoutsSaveIsSuccess={processingTimeoutsMutation.isSuccess}
        timeoutsError={timeoutsError}
      />

      <TranscriptNormalizationSection />
      </SettingsCategoryPanel>

      <SettingsCategoryPanel category="detection" activeCategory={activeCategory}>
      <SettingsGroupHeader title="Detection and patterns" />

      <div>
        <SegmentActionsSection
          segmentCategoryActions={settings?.segmentCategoryActions?.value ?? settings?.defaults?.segmentCategoryActions ?? {}}
          onSegmentCategoryActionChange={(category, action) =>
            tunableMutation.mutate({ segmentCategoryActions: { [category]: action } })}
          segmentOverrideActions={settings?.segmentOverrideActions?.value ?? settings?.defaults?.segmentOverrideActions ?? {}}
          onSegmentOverrideActionChange={(key, action) =>
            tunableMutation.mutate({ segmentOverrideActions: { [key]: action } })}
          detectShowSegments={settings?.detectShowSegments?.value ?? settings?.defaults?.detectShowSegments ?? false}
          onDetectShowSegmentsChange={(v) => tunableMutation.mutate({ detectShowSegments: v })}
          snipShortAsks={settings?.snipShortAsks?.value ?? settings?.defaults?.snipShortAsks ?? false}
          onSnipShortAsksChange={(v) => tunableMutation.mutate({ snipShortAsks: v })}
        />
      </div>

      <AdDetectionSection
        minCutConfidence={minCutConfidence}
        onMinCutConfidenceChange={setMinCutConfidence}
        minContentBetweenAdsSeconds={minContentBetweenAdsSeconds}
        onMinContentBetweenAdsSecondsChange={setMinContentBetweenAdsSeconds}
        adDetectionExcludeStartSeconds={adDetectionExcludeStartSeconds}
        onAdDetectionExcludeStartSecondsChange={setAdDetectionExcludeStartSeconds}
        maxAdDurationSeconds={maxAdDurationSeconds}
        onMaxAdDurationSecondsChange={setMaxAdDurationSeconds}
        maxAdDurationConfirmedSeconds={maxAdDurationConfirmedSeconds}
        onMaxAdDurationConfirmedSecondsChange={setMaxAdDurationConfirmedSeconds}
        maxLlmWindowAdSeconds={maxLlmWindowAdSeconds}
        onMaxLlmWindowAdSecondsChange={setMaxLlmWindowAdSeconds}
        maxUncorroboratedCutShare={maxUncorroboratedCutShare}
        onMaxUncorroboratedCutShareChange={setMaxUncorroboratedCutShare}
        verificationMissHoldMinConfidence={verificationMissHoldMinConfidence}
        onVerificationMissHoldMinConfidenceChange={setVerificationMissHoldMinConfidence}
        verificationMissAutocutMinConfidence={verificationMissAutocutMinConfidence}
        onVerificationMissAutocutMinConfidenceChange={setVerificationMissAutocutMinConfidence}
        learningMinConfidence={learningMinConfidence}
        onLearningMinConfidenceChange={setLearningMinConfidence}
        learningMinConfidenceLong={learningMinConfidenceLong}
        onLearningMinPatternDurationChange={setLearningMinPatternDuration}
        learningMinPatternDuration={learningMinPatternDuration}
        onLearningMaxPatternDurationChange={setLearningMaxPatternDuration}
        learningMaxPatternDuration={learningMaxPatternDuration}
        onLearningMinConfidenceLongChange={setLearningMinConfidenceLong}
        differentialMeasuredCorrMax={differentialMeasuredCorrMax}
        onDifferentialMeasuredCorrMaxChange={setDifferentialMeasuredCorrMax}
        differentialHoldMinSeconds={differentialHoldMinSeconds}
        holdForReview={settings?.holdForReview?.value ?? settings?.defaults?.holdForReview ?? false}
        onHoldForReviewChange={(v) => tunableMutation.mutate({ holdForReview: v })}
        spliceVetoEnabled={spliceVetoEnabled}
        onSpliceVetoEnabledChange={setSpliceVetoEnabled}
        audioAnalysisEnabled={audioAnalysisEnabled}
        onAudioAnalysisEnabledChange={setAudioAnalysisEnabled}
        spliceEvidenceEnabled={spliceEvidenceEnabled}
        onSpliceEvidenceEnabledChange={setSpliceEvidenceEnabled}
        vadGapCutSpeechlessAdjacent={vadGapCutSpeechlessAdjacent}
        onVadGapCutSpeechlessAdjacentChange={setVadGapCutSpeechlessAdjacent}
        transcriptDifferentialEnabled={transcriptDifferentialEnabled}
        onTranscriptDifferentialEnabledChange={setTranscriptDifferentialEnabled}
        onDifferentialHoldMinSecondsChange={setDifferentialHoldMinSeconds}
      />

      <AdReviewerSection
        reviewer={reviewer}
        onChange={handleReviewerChange}
        audioProbe={settings?.reviewerAudioProbe}
        audioTestDisabled={hasChanges}
        onTestAudio={async () => {
          const probe = await testReviewerAudio();
          queryClient.invalidateQueries({ queryKey: ['settings'] });
          return probe;
        }}
        needsLlm={settings?.reviewerNeedsLlm ?? false}
        reviewerCanRun={status?.llm?.reviewer?.canRun === true}
        runsOn={describeReviewRoute(reviewProviders, reviewModels, LLM_PROVIDER_LABELS)}
        onResetPrompts={() => resetPromptsMutation.mutate()}
        resetIsPending={resetPromptsMutation.isPending}
        reviewPromptIsDefault={settings?.reviewPrompt.isDefault}
        resurrectPromptIsDefault={settings?.resurrectPrompt.isDefault}
        onResetReviewPrompt={() => resetPromptMutation.mutate('review')}
        onResetResurrectPrompt={() => resetPromptMutation.mutate('resurrect')}
      />

      <AudioFingerprintingSection
        fingerprint={fingerprint}
        limits={fingerprintLimits(settings)}
        onChange={setFingerprint}
        onFieldIssue={reportFieldIssue}
      />

      <SeedSponsorsSection
        detection={settings?.seedSponsorsDetection?.value ?? settings?.defaults?.seedSponsorsDetection ?? true}
        verification={settings?.seedSponsorsVerification?.value ?? settings?.defaults?.seedSponsorsVerification ?? true}
        reviewer={settings?.seedSponsorsReviewer?.value ?? settings?.defaults?.seedSponsorsReviewer ?? true}
        resurrect={settings?.seedSponsorsResurrect?.value ?? settings?.defaults?.seedSponsorsResurrect ?? true}
        onChange={(key, v) => tunableMutation.mutate({ [key]: v })}
      />

      <PromptsSection
        systemPrompt={systemPrompt}
        verificationPrompt={verificationPrompt}
        chapterPrompt={chapterPrompt}
        systemPromptOverride={systemPromptOverride}
        verificationPromptOverride={verificationPromptOverride}
        chapterPromptOverride={chapterPromptOverride}
        patternCleanupPrompt={patternCleanupPrompt}
        onSystemPromptChange={setSystemPrompt}
        onVerificationPromptChange={setVerificationPrompt}
        onChapterPromptChange={setChapterPrompt}
        onSystemPromptOverrideChange={setSystemPromptOverride}
        onVerificationPromptOverrideChange={setVerificationPromptOverride}
        onChapterPromptOverrideChange={setChapterPromptOverride}
        onPatternCleanupPromptChange={setPatternCleanupPrompt}
        onResetPrompts={() => resetPromptsMutation.mutate()}
        resetIsPending={resetPromptsMutation.isPending}
        systemPromptIsDefault={settings?.systemPrompt.isDefault}
        verificationPromptIsDefault={settings?.verificationPrompt.isDefault}
        chapterPromptIsDefault={settings?.chapterPrompt.isDefault}
        patternCleanupPromptIsDefault={settings?.patternCleanupPrompt?.isDefault}
        onResetSystemPrompt={() => resetPromptMutation.mutate('system')}
        onResetVerificationPrompt={() => resetPromptMutation.mutate('verification')}
        onResetChapterPrompt={() => resetPromptMutation.mutate('chapter')}
        onResetPatternCleanupPrompt={() => resetPromptMutation.mutate('pattern_cleanup')}
      />

      <PatternCleanupSection
        primaryProvider={llmProvider}
        primaryBaseUrl={llmProvider === LLM_PROVIDERS.SYSTEMONE_COMPATIBLE ? systemoneBaseUrl : openaiBaseUrl}
        secondaryProvider={secondaryProviderEnabled && secondaryProvider ? secondaryProvider : ''}
        secondaryBaseUrl={secondaryProviderBaseUrl}
        detectionModel={selectedModel}
        secondaryEnabled={secondaryProviderEnabled}
        detectionSlot={detectionSlot}
        providerIdentityHasUnsavedChanges={providerIdentityHasUnsavedChanges}
      />

      <CommunityPatternsSection />

      <SettingsGroupHeader title="Experiments" />

      <ExperimentsSection
        addressingMode={settings?.adAddressingMode?.value ?? settings?.defaults?.adAddressingMode ?? 'timestamps'}
        onAddressingModeChange={(v) => tunableMutation.mutate({ adAddressingMode: v })}
      />

      <AudioCueDetectionSection audioCue={audioCue} onChange={setAudioCue} />

      <PositionalPriorSection
        enabled={positionalPriorEnabled}
        onChange={setPositionalPriorEnabled}
      />
      </SettingsCategoryPanel>

      <SettingsCategoryPanel category="output" activeCategory={activeCategory}>
      <SettingsGroupHeader title="Output" />

      <AudioSection
        audioBitrate={audioBitrate}
        onAudioBitrateChange={setAudioBitrate}
        audioEncoderCompressionLevel={audioEncoderCompressionLevel}
        onAudioEncoderCompressionLevelChange={setAudioEncoderCompressionLevel}
        audioReplacementSoundEnabled={audioReplacementSoundEnabled}
        onAudioReplacementSoundEnabledChange={setAudioReplacementSoundEnabled}
        audioMp3StreamCopyEnabled={audioMp3StreamCopyEnabled}
        onAudioMp3StreamCopyEnabledChange={setAudioMp3StreamCopyEnabled}
        audioNormalizeEnabled={audioNormalizeEnabled}
        onAudioNormalizeEnabledChange={setAudioNormalizeEnabled}
        audioNormalizeIntensity={audioNormalizeIntensity}
        onAudioNormalizeIntensityChange={setAudioNormalizeIntensity}
        maxAudioDownloadMb={maxAudioDownloadMb}
        onMaxAudioDownloadMbChange={setMaxAudioDownloadMb}
        localUploadMaxMb={localUploadMaxMb}
        onLocalUploadMaxMbChange={setLocalUploadMaxMb}
      />

      <Podcasting20Section
        vttTranscriptsEnabled={vttTranscriptsEnabled}
        chaptersEnabled={chaptersEnabled}
        chaptersInNotes={chaptersInNotes}
        reviewLinksInNotes={reviewLinksInNotes}
        processingSummaryInNotes={processingSummaryInNotes}
        usePublisherAssets={usePublisherAssets}
        onVttTranscriptsEnabledChange={setVttTranscriptsEnabled}
        onChaptersEnabledChange={setChaptersEnabled}
        onChaptersInNotesChange={setChaptersInNotes}
        onReviewLinksInNotesChange={setReviewLinksInNotes}
        onProcessingSummaryInNotesChange={setProcessingSummaryInNotes}
        onUsePublisherAssetsChange={setUsePublisherAssets}
        chaptersMode={(settings?.chaptersMode?.value ?? settings?.defaults?.chaptersMode ?? 'auto') as 'auto' | 'generate' | 'off'}
        unsupportedChaptersRoute={unsupportedChaptersRoute}
        onChaptersModeChange={(v) => tunableMutation.mutate({ chaptersMode: v })}
        adChapters={{
          chaptersEnabled,
          includeHeld: adChaptersIncludeHeld,
          titleFormat: adChapterTitleFormat,
          heldTitleFormat: adChapterHeldTitleFormat,
          resumeTitle: adChapterResumeTitle,
          minConfidence: adChapterMinConfidence,
          onIncludeHeldChange: setAdChaptersIncludeHeld,
          onTitleFormatChange: setAdChapterTitleFormat,
          onHeldTitleFormatChange: setAdChapterHeldTitleFormat,
          onResumeTitleChange: setAdChapterResumeTitle,
          onMinConfidenceChange: setAdChapterMinConfidence,
        }}
        geometry={
          settings?.stageTunables && settings?.stageTunableDefaults
            ? {
                tunables: settings.stageTunables,
                defaults: settings.stageTunableDefaults,
                onSave: (payload) => chapterGeometryMutation.mutate(payload),
                saveIsPending: chapterGeometryMutation.isPending,
                saveIsSuccess: chapterGeometryMutation.isSuccess,
                saveError: chapterGeometryMutation.error
                  ? (chapterGeometryMutation.error as Error).message
                  : null,
              }
            : undefined
        }
      />

      <CoverArtSection
        artworkWatermarkEnabled={artworkWatermarkEnabled}
        onArtworkWatermarkEnabledChange={setArtworkWatermarkEnabled}
        artworkBadgePosition={artworkBadgePosition}
        onArtworkBadgePositionChange={setArtworkBadgePosition}
        maxArtworkBytes={maxArtworkBytes}
        onMaxArtworkBytesChange={setMaxArtworkBytes}
        onRefreshArtwork={() => refreshArtworkMutation.mutate()}
        refreshArtworkPending={refreshArtworkMutation.isPending}
      />
      </SettingsCategoryPanel>

      <SettingsCategoryPanel category="data" activeCategory={activeCategory}>
      <SettingsGroupHeader title="Data and security" />

      <OutboundRequestsSection />

      <StorageRetentionSection
        keepOriginalAudio={keepOriginalAudio}
        onKeepOriginalAudioChange={(enabled) => {
          setKeepOriginalAudio(enabled);
          audioSettingsMutation.mutate(enabled);
        }}
        keepOriginalSaveIsPending={audioSettingsMutation.isPending}
        retentionEnabled={retentionEnabled}
        retentionDays={retentionDays}
        onRetentionEnabledChange={setRetentionEnabled}
        onRetentionDaysChange={setRetentionDays}
        originalRetentionDays={originalRetentionDays}
        onOriginalRetentionDaysChange={setOriginalRetentionDays}
        unfetchedRetentionDays={unfetchedRetentionDays}
        onUnfetchedRetentionDaysChange={setUnfetchedRetentionDays}
        fetchedRetentionGraceDays={fetchedRetentionGraceDays}
        onFetchedRetentionGraceDaysChange={setFetchedRetentionGraceDays}
        onSave={() => retentionMutation.mutate({
          days: retentionEnabled ? retentionDays : 0,
          originalDays: Math.min(originalRetentionDays, retentionDays),
          unfetchedDays: unfetchedRetentionDays,
          graceDays: fetchedRetentionGraceDays,
        })}
        saveIsPending={retentionMutation.isPending}
        saveIsSuccess={retentionMutation.isSuccess}
        saveError={retentionMutation.error ? getErrorMessage(retentionMutation.error, 'Could not save retention settings.') : null}
      />

      <DataManagementSection
        onResetEpisodes={() => cleanupMutation.mutate()}
        resetIsPending={cleanupMutation.isPending}
        resetData={cleanupMutation.data}
        maxRssBytes={maxRssBytes}
        onMaxRssBytesChange={setMaxRssBytes}
      />

      <TroubleshootingSection />

      <DatabaseStatsSection database={status?.database} />

      <DatabaseBackupSection />

      <NotificationsSection />

      <CulvertSection />

      <AuthenticatedFeedsSection />

      <SecuritySection
        isPasswordSet={isPasswordSet}
        setupAccess={setupAccess}
        setupTokenSource={setupTokenSource}
        setupLogLocation={setupLogLocation}
        logout={logout}
        refreshStatus={refreshStatus}
        cryptoReady={providersState?.cryptoReady ?? false}
        plaintextSecretsCount={status?.security?.plaintextSecretsCount ?? 0}
      />

      </SettingsCategoryPanel>

      <SettingsCategoryPanel category="device" activeCategory={activeCategory}>
      <DeviceManagementSection />
      </SettingsCategoryPanel>
        </div>
      </div>

      </SearchableSectionGroup>
      </SettingsSectionTargetContext.Provider>

      {/* Error display */}
      {(updateMutation.error || resetMutation.error || resetPromptsMutation.error || resetPromptMutation.error) && (
        <div role="alert" className="p-4 rounded-lg bg-destructive/10 text-destructive-on-tint">
          <p>{((updateMutation.error || resetMutation.error || resetPromptsMutation.error || resetPromptMutation.error) as Error).message}</p>
        </div>
      )}

      {/* Sticky save bar */}
      {(hasChanges || hasInvalidField) && (
        <div
          data-viewport-inset="bottom"
          className="safe-x safe-x-fill safe-x-wide pb-[env(safe-area-inset-bottom)] max-md:pb-0 fixed above-bottom-nav left-0 right-0 z-40 border-t border-border bg-background/80 backdrop-blur-md"
        >
          <div className="max-w-3xl lg:max-w-5xl mx-auto flex items-center justify-between gap-4 py-3">
            <ConfirmResetButton
              label="Reset all"
              title="Also clears your AI model choices; you may need to pick them again."
              confirmHint="Also clears your AI model choices; you may need to pick them again."
              isPending={resetMutation.isPending}
              onConfirm={() => resetMutation.mutate()}
            />
            <DemoDisabled>
              <button
                onClick={() => {
                  // An entry that cannot be saved holds the whole save until it is fixed.
                  const blocked = FIELDS.find((f) => f.invalid);
                  if (blocked) blocked.focus?.();
                  else updateMutation.mutate();
                }}
                disabled={updateMutation.isPending}
                className={`${btnLg} ${btnPrimary}`}
              >
                {updateMutation.isPending ? 'Saving...' : 'Save changes'}
              </button>
            </DemoDisabled>
          </div>
        </div>
      )}
    </div>
  );
}

export default Settings;
