import { apiRequest } from './client';
import { describePatternAudioOutcome, type FingerprintOutcome, type PatternScope, type PatternSource } from './patterns';
import type { SegmentCategory } from '../utils/segmentCategory';

export const patternCleanupQueryKey = ['patternCleanup'] as const;

export type CleanupKind = 'trim' | 'split' | 'rename' | 'retire' | 'flag' | 'category' | 'unnamed_sponsor';
export type CleanupStatus = 'pending' | 'approved' | 'rejected' | 'undone';
// Sponsor-name proposals live apart from the pattern ones and have their own routes.
export type SponsorCleanupKind = 'sponsor_rename' | 'sponsor_merge' | 'sponsor_not_sponsor';

export interface PatternCleanupSettings {
  enabled: boolean;
  cron: string;
  batchSize: number;
  unusedDays: number;
  // Review newly learned patterns in the background and apply a plain trim or split.
  autoApplyNew: boolean;
  // Slot string as the AI Models card sends it; '' inherits detection.
  provider: string;
  // '' inherits the detection model.
  model: string;
}

// Most patterns one cleanup selection may hold.
export const PATTERN_CLEANUP_SELECTION_LIMIT = 1000;

// Progress of a selection of more than 50 patterns; null in the status for smaller ones.
export interface PatternCleanupSelection {
  state: 'running' | 'finished' | 'stopped';
  reason: 'run_failed' | 'lock_timeout' | 'llm_disabled' | 'interrupted' | 'error' | null;
  error: string | null;
  totalPatterns: number;
  patternsDone: number;
  totalBatches: number;
  batchesDone: number;
  currentBatch: number | null;
  currentRunId: number | null;
  runIds: number[];
  startedAt: string;
  finishedAt: string | null;
}

export interface PatternCleanupStatus extends PatternCleanupSettings {
  // The run holding the cleanup lock and the patterns it has reviewed so far; null when none does.
  run?: { id: number; patternsDone: number } | null;
  selection?: PatternCleanupSelection | null;
  modelMissing: boolean;
  inProgress: boolean;
  // Start of the newest run, including one still running.
  lastRun: string | null;
  lastError: string | null;
  // The newest finished run.
  lastSummary: PatternCleanupRun | null;
  pending: { total: number; byKind: Partial<Record<CleanupKind, number>> };
  sponsorPending: { total: number; byKind: Partial<Record<SponsorCleanupKind, number>> };
}

interface PatternCleanupRun {
  id: number;
  startedAt: string | null;
  finishedAt: string | null;
  status: 'running' | 'completed' | 'failed';
  forced: boolean;
  trigger: string | null;
  model: string | null;
  provider: string | null;
  credentialSlot: string | null;
  reviewedCount: number;
  suggestedCount: number;
  skippedCount: number;
  errorCount: number;
  error: string | null;
}

export interface TrimPayload { text: string; sponsor?: string; category?: SegmentCategory }
export interface SplitPayload { pieces: Array<{ text: string; sponsor: string; category?: SegmentCategory }> }
export interface RenamePayload { sponsor: string; category?: SegmentCategory }
export interface CategoryPayload { category: SegmentCategory }
export interface UnnamedSponsorPayload { sponsor: string }
export interface RetirePayload {
  unusedDays: number;
  lastMatchedAt: string | null;
  confirmationCount: number;
}
export interface FlagPayload {
  falsePositiveCount: number;
  confirmationCount: number;
  contaminated: boolean;
  contaminationReason: string | null;
  recommended: 'disable' | 'trim';
  trimText?: string;
  sponsor?: string;
  category?: SegmentCategory;
}

// Pattern snapshot taken when the suggestion was made.
interface CleanupBefore {
  textTemplate: string | null;
  category?: SegmentCategory | null;
  sourceContext?: string | null;
  sponsor: string | null;
  introVariants: string[];
  outroVariants: string[];
  isActive: boolean | number | null;
  disabledReason: string | null;
}

interface CleanupPatternSummary {
  id: number;
  sponsor: string | null;
  source?: PatternSource;
  scope: PatternScope;
  networkId: string | null;
  podcastTitle: string | null;
  isActive: boolean;
  confirmationCount: number;
  falsePositiveCount: number;
  lastMatchedAt: string | null;
  createdAt: string | null;
}

export interface PatternCleanupSuggestion extends FingerprintOutcome {
  id: number;
  runId: number | null;
  patternId: number;
  kind: CleanupKind;
  status: CleanupStatus;
  confidence: number | null;
  reasons: string[];
  payload: TrimPayload | SplitPayload | RenamePayload | RetirePayload | FlagPayload | CategoryPayload | UnnamedSponsorPayload;
  before: CleanupBefore | null;
  // auto is true when the background pass applied it; absent when a person approved.
  applied: (Record<string, unknown> & { auto?: boolean; audioDisabled?: boolean }) | null;
  createdAt: string;
  reviewedAt: string | null;
  // Present on the list endpoint only.
  pattern?: CleanupPatternSummary;
}

interface SuggestionQuery {
  status?: CleanupStatus;
  kind?: CleanupKind;
  limit?: number;
  offset?: number;
  // Keyset cursor: only suggestions with id below this are returned.
  beforeId?: number;
}

type BulkResult = ({ id: number; status: CleanupStatus } & FingerprintOutcome) | { id: number; error: 'not_found' | 'invalid_transition' | 'stale_suggestion' };

export async function getPatternCleanupStatus(): Promise<PatternCleanupStatus> {
  return apiRequest<PatternCleanupStatus>('/patterns/cleanup');
}

export async function updatePatternCleanupSettings(
  body: Partial<PatternCleanupSettings>,
): Promise<PatternCleanupSettings> {
  return apiRequest<PatternCleanupSettings>('/settings/pattern-cleanup', { method: 'PUT', body });
}

export async function runPatternCleanup(force = false, patternIds?: number[]): Promise<{ runId: number; batches?: number }> {
  return apiRequest<{ runId: number; batches?: number }>('/patterns/cleanup/run', {
    method: 'POST',
    body: patternIds ? { force, patternIds } : { force },
    skipRetry: true,
  });
}

const PATTERN_SUGGESTIONS_PATH = '/patterns/cleanup/suggestions';
const SPONSOR_SUGGESTIONS_PATH = '/patterns/cleanup/sponsor-suggestions';

async function listSuggestions<T>(basePath: string, query: object): Promise<T[]> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined) continue;
    params.set(key === 'beforeId' ? 'before_id' : key, String(value));
  }
  const qs = params.toString();
  const res = await apiRequest<{ suggestions: T[] }>(`${basePath}${qs ? `?${qs}` : ''}`);
  return res.suggestions;
}

function suggestionAction<T>(basePath: string, id: number, action: 'approve' | 'reject' | 'undo') {
  return apiRequest<T>(`${basePath}/${id}/${action}`, { method: 'POST' });
}

export function getPatternCleanupSuggestions(
  query: SuggestionQuery = {},
): Promise<PatternCleanupSuggestion[]> {
  return listSuggestions<PatternCleanupSuggestion>(PATTERN_SUGGESTIONS_PATH, query);
}

export interface SponsorState {
  id: number;
  name: string;
  aliases: string[];
  isActive: boolean;
  origin: string | null;
}

export interface SponsorCleanupSuggestion {
  id: number;
  runId: number | null;
  sponsorId: number;
  kind: SponsorCleanupKind;
  status: CleanupStatus;
  confidence: number | null;
  reasons: string[];
  // sponsor_rename: the corrected name. sponsor_merge: the surviving sponsor. sponsor_not_sponsor: empty.
  payload: { name?: string; intoId?: number; into?: string };
  before: { sponsor: SponsorState; target?: SponsorState } | null;
  applied: Record<string, unknown> | null;
  createdAt: string;
  reviewedAt: string | null;
  sponsor?: { id: number; name: string; isActive: boolean; patternCount?: number };
}

export function getSponsorCleanupSuggestions(
  query: Omit<SuggestionQuery, 'kind'> & { kind?: SponsorCleanupKind } = {},
): Promise<SponsorCleanupSuggestion[]> {
  return listSuggestions<SponsorCleanupSuggestion>(SPONSOR_SUGGESTIONS_PATH, query);
}

export const approveSponsorCleanupSuggestion = (id: number) =>
  suggestionAction<SponsorCleanupSuggestion>(SPONSOR_SUGGESTIONS_PATH, id, 'approve');
export const rejectSponsorCleanupSuggestion = (id: number) =>
  suggestionAction<SponsorCleanupSuggestion>(SPONSOR_SUGGESTIONS_PATH, id, 'reject');
export const undoSponsorCleanupSuggestion = (id: number) =>
  suggestionAction<SponsorCleanupSuggestion>(SPONSOR_SUGGESTIONS_PATH, id, 'undo');

// Audio note for a decision; the fingerprint-off sentence only follows an approval, not a reject or undo.
export function describeCleanupAudio(result: PatternCleanupSuggestion): string | null {
  const base = describePatternAudioOutcome(result);
  if (result.status !== 'approved' || !result.applied?.audioDisabled) return base;
  return [base, AUDIO_OFF_TEXT].filter(Boolean).join(' ');
}

export const AUDIO_OFF_TEXT = 'The old audio fingerprint is turned off, so the pattern still matches by its text. Undo turns it back on.';

export const approveCleanupSuggestion = (id: number) =>
  suggestionAction<PatternCleanupSuggestion>(PATTERN_SUGGESTIONS_PATH, id, 'approve');
export const rejectCleanupSuggestion = (id: number) =>
  suggestionAction<PatternCleanupSuggestion>(PATTERN_SUGGESTIONS_PATH, id, 'reject');
export const undoCleanupSuggestion = (id: number) =>
  suggestionAction<PatternCleanupSuggestion>(PATTERN_SUGGESTIONS_PATH, id, 'undo');

export async function bulkCleanupSuggestions(
  ids: number[],
  action: 'approve' | 'reject',
): Promise<BulkResult[]> {
  const res = await apiRequest<{ results: BulkResult[] }>('/patterns/cleanup/suggestions/bulk', {
    method: 'POST',
    body: { ids, action },
  });
  return res.results;
}
