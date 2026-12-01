import { apiRequest } from './client';
import type { FingerprintOutcome, PatternScope } from './patterns';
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
  // Slot string as the AI Models card sends it; '' inherits detection.
  provider: string;
  // '' inherits the detection model.
  model: string;
}

export interface PatternCleanupStatus extends PatternCleanupSettings {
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
  applied: Record<string, unknown> | null;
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

export async function runPatternCleanup(force = false): Promise<{ runId: number }> {
  return apiRequest<{ runId: number }>('/patterns/cleanup/run', {
    method: 'POST',
    body: { force },
    skipRetry: true,
  });
}

export async function getPatternCleanupSuggestions(
  query: SuggestionQuery = {},
): Promise<PatternCleanupSuggestion[]> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined) continue;
    params.set(key === 'beforeId' ? 'before_id' : key, String(value));
  }
  const qs = params.toString();
  const res = await apiRequest<{ suggestions: PatternCleanupSuggestion[] }>(
    `/patterns/cleanup/suggestions${qs ? `?${qs}` : ''}`,
  );
  return res.suggestions;
}

function suggestionAction(id: number, action: 'approve' | 'reject' | 'undo') {
  return apiRequest<PatternCleanupSuggestion>(`/patterns/cleanup/suggestions/${id}/${action}`, {
    method: 'POST',
  });
}

export interface SponsorState {
  id: number;
  name: string;
  aliases: string[];
  tags: string[];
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
  // sponsor_rename: the corrected name. sponsor_merge: the surviving sponsor and the tags it gains. sponsor_not_sponsor: empty.
  payload: { name?: string; intoId?: number; into?: string; gainedTags?: string[] };
  before: { sponsor: SponsorState; target?: SponsorState } | null;
  applied: Record<string, unknown> | null;
  createdAt: string;
  reviewedAt: string | null;
  sponsor?: { id: number; name: string; isActive: boolean; patternCount?: number };
}

export async function getSponsorCleanupSuggestions(
  query: Omit<SuggestionQuery, 'kind'> & { kind?: SponsorCleanupKind } = {},
): Promise<SponsorCleanupSuggestion[]> {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined) continue;
    params.set(key === 'beforeId' ? 'before_id' : key, String(value));
  }
  const qs = params.toString();
  const res = await apiRequest<{ suggestions: SponsorCleanupSuggestion[] }>(
    `/patterns/cleanup/sponsor-suggestions${qs ? `?${qs}` : ''}`,
  );
  return res.suggestions;
}

function sponsorSuggestionAction(id: number, action: 'approve' | 'reject' | 'undo') {
  return apiRequest<SponsorCleanupSuggestion>(`/patterns/cleanup/sponsor-suggestions/${id}/${action}`, {
    method: 'POST',
  });
}

export const approveSponsorCleanupSuggestion = (id: number) => sponsorSuggestionAction(id, 'approve');
export const rejectSponsorCleanupSuggestion = (id: number) => sponsorSuggestionAction(id, 'reject');
export const undoSponsorCleanupSuggestion = (id: number) => sponsorSuggestionAction(id, 'undo');

export const approveCleanupSuggestion = (id: number) => suggestionAction(id, 'approve');
export const rejectCleanupSuggestion = (id: number) => suggestionAction(id, 'reject');
export const undoCleanupSuggestion = (id: number) => suggestionAction(id, 'undo');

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
