import type { QueryClient } from '@tanstack/react-query';
import { apiRequest } from './client';
import type { ProcessingStatus } from './status';
import type { SystemStatus } from './types';

export const COMMUNITY_SYNC_KEY = ['communitySync'] as const;
export const COMMUNITY_SYNC_STATUS_KEY = ['communitySyncStatus'] as const;

// Poll interval while AdSieve work (the outbox, a cleanup review) runs in the background.
export const ADSIEVE_POLL_MS = 2000;
export const ADSIEVE_BATCH_LIMIT = 50;

// Everything that reads the sync settings, status or System health after a change to them.
export function invalidateCommunitySync(queryClient: QueryClient): void {
  queryClient.invalidateQueries({ queryKey: COMMUNITY_SYNC_KEY });
  queryClient.invalidateQueries({ queryKey: COMMUNITY_SYNC_STATUS_KEY });
  queryClient.invalidateQueries({ queryKey: ['status'] });
}

// Clears only the hold fields on every cached status copy so notices disappear without a refetch and reachability stays.
function withoutHold<T extends { patternServer?: { holdUntil: string | null; holdSince: string | null } | null }>(current: T | undefined): T | undefined {
  if (!current?.patternServer) return current;
  return { ...current, patternServer: { ...current.patternServer, holdUntil: null, holdSince: null } };
}

export function clearPatternHold(queryClient: QueryClient): void {
  queryClient.setQueryData<SystemStatus>(['status'], withoutHold);
  queryClient.setQueryData<SystemStatus>(['status-probe'], withoutHold);
  queryClient.setQueryData<ProcessingStatus>(['processing-status'], withoutHold);
}

export type CommunityConsent = 'neither' | 'receive' | 'contribute';
export type CommunitySyncFrequency = 'daily' | 'weekly';

export interface CommunitySyncSettings {
  // null until the operator answers; nothing is sent to the pattern server before then.
  consent: CommunityConsent | null;
  consentPromptMoved: boolean;
  // Read only: consent is receive or contribute.
  enabled: boolean;
  serverUrl: string;
  frequency: CommunitySyncFrequency;
  nextSyncAt: string | null;
  lastRun: string | null;
  lastSuccessAt: string | null;
  lastChanged: number | null;
  lastError: string | null;
  lastSummary: string | null;
  cursor: number;
  categories: string[];
  categoryBreakdown: Record<string, number>;
  instanceIdSet: boolean;
  publicSubmitterId: string | null;
  cryptoReady: boolean;
  serverContract: string | null;
  writesPaused: { reason: string; server: string; pinned: string } | null;
  // Kill switch: false keeps synced patterns out of matching while they stay on the instance and keep syncing.
  communityPatternsMatchingEnabled: boolean;
  // Sync-history copies kept, 1 to 3.
  communitySnapshotsKeep: number;
}

export async function getCommunitySyncSettings(): Promise<CommunitySyncSettings> {
  return apiRequest<CommunitySyncSettings>('/settings/community-sync');
}

export async function updateCommunitySyncSettings(args: {
  consent?: CommunityConsent;
  serverUrl?: string;
  frequency?: CommunitySyncFrequency;
  categories?: string[];
  instanceId?: string;
  communityPatternsMatchingEnabled?: boolean;
  communitySnapshotsKeep?: number;
}): Promise<CommunitySyncSettings> {
  return apiRequest<CommunitySyncSettings>('/settings/community-sync', {
    method: 'PUT',
    body: args,
  });
}

export async function getCommunityInstanceId(): Promise<{ instanceId: string }> {
  return apiRequest<{ instanceId: string }>('/settings/community-sync/instance-id');
}

export interface CommunitySyncStatus extends CommunitySyncSettings {
  running: boolean;
}

export async function getCommunitySyncStatus(): Promise<CommunitySyncStatus> {
  return apiRequest<CommunitySyncStatus>('/community-patterns/sync-status');
}

export async function startCommunitySync(full = false): Promise<{ started: boolean }> {
  return apiRequest<{ started: boolean }>('/community-patterns/sync', { method: 'POST', body: { full } });
}

export async function retryCommunityHold(): Promise<{ cleared: boolean; released: number }> {
  return apiRequest<{ cleared: boolean; released: number }>('/community-patterns/hold/retry', { method: 'POST' });
}

interface CommunityPurgeResult {
  deleted: number;
  // True when receiving is on, so the next sync downloads the patterns again.
  comesBack: boolean;
  nextSyncAt: string | null;
}

export async function purgeAllCommunityPatterns(): Promise<CommunityPurgeResult> {
  return apiRequest<CommunityPurgeResult>('/community-patterns/all', {
    method: 'DELETE',
    body: { confirm: true },
  });
}

export interface CommunitySnapshot {
  id: number;
  takenAt: string;
  patternCount: number;
  cursor: string | null;
}

export interface CommunityRestoreResult {
  restored: number;
  reinserted: number;
  reinsertedNewId: number;
  removed: number;
  skippedProtected: number;
}

export async function getCommunitySnapshots(): Promise<{ snapshots: CommunitySnapshot[] }> {
  return apiRequest<{ snapshots: CommunitySnapshot[] }>('/community-patterns/snapshots');
}

export async function restoreCommunitySnapshot(id: number): Promise<CommunityRestoreResult> {
  return apiRequest<CommunityRestoreResult>(`/community-patterns/snapshots/${id}/restore`, { method: 'POST' });
}

interface ReviewerSettings {
  updatePatternsFromReviewerAdjustments: boolean;
  minTrimThreshold: number;
  parallelAds: number;
  parallelAdsDefault: number;
}

export async function getReviewerSettings(): Promise<ReviewerSettings> {
  return apiRequest<ReviewerSettings>('/settings/reviewer');
}

export async function updateReviewerSettings(args: Partial<ReviewerSettings>): Promise<ReviewerSettings> {
  return apiRequest<ReviewerSettings>('/settings/reviewer', {
    method: 'PUT',
    body: args,
  });
}

export interface FeedTagBreakdown {
  effective: string[];
  rss: string[];
  episode: string[];
  user: string[];
}

export async function getFeedTags(slug: string): Promise<FeedTagBreakdown> {
  return apiRequest<FeedTagBreakdown>(`/feeds/${encodeURIComponent(slug)}/tags`);
}

export async function setFeedUserTags(slug: string, userTags: string[]): Promise<FeedTagBreakdown> {
  return apiRequest<FeedTagBreakdown>(`/feeds/${encodeURIComponent(slug)}/tags`, {
    method: 'PUT',
    body: { user_tags: userTags },
  });
}

export async function updateSponsorTags(sponsorId: number, tags: string[]): Promise<{ sponsor_id: number; tags: string[] }> {
  return apiRequest(`/sponsors/${sponsorId}/tags`, {
    method: 'PUT',
    body: { tags },
  });
}

interface TagVocabularyEntry {
  tag: string;
  description: string;
}

interface TagVocabulary {
  vocabulary_version: number;
  all_tags: string[];
  podcast_genres: TagVocabularyEntry[];
  sponsor_industries: TagVocabularyEntry[];
  special_tags: TagVocabularyEntry[];
}

export async function getTagVocabulary(): Promise<TagVocabulary> {
  return apiRequest<TagVocabulary>('/tags/vocabulary');
}

export interface SubmitItem {
  id: number;
  tier: 'all' | 'network' | 'ad_platform' | 'show';
  overrides?: { sponsor?: string; sponsor_aliases?: string[]; sponsor_tags?: string[] };
}

export interface SubmitOutcome {
  id: number;
  outboxId: number | null;
  outcome: 'queued' | 'confirmed_existing' | 'refused';
  reasons?: string[];
}

export async function submitCommunityPatterns(items: SubmitItem[]): Promise<{ items: SubmitOutcome[] }> {
  return apiRequest<{ items: SubmitOutcome[] }>('/community-patterns/submit', {
    method: 'POST', body: { items }, skipRetry: true,
  });
}

export interface OutboxItem {
  id: number;
  kind: 'submit' | 'vote';
  patternId: number | null;
  status: 'pending' | 'sending' | 'done' | 'failed';
  result: { result?: string; reasons?: Array<{ code: string; message: string }>; rechecked?: string } | null;
  lastError: string | null;
  nextAttemptAt: string | null;
}

export async function getCommunityOutbox(ids: number[]): Promise<{ items: OutboxItem[] }> {
  return apiRequest<{ items: OutboxItem[] }>(`/community-patterns/outbox?ids=${ids.join(',')}`);
}
