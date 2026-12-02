import { apiRequest } from './client';
import type { SegmentCategory } from '../utils/segmentCategory';

export interface CommunitySyncSettings {
  enabled: boolean;
  cron: string;
  lastRun: string | null;
  lastError: string | null;
  manifestVersion: string | null;
  lastSummary: string | null;
  // Segment categories this install accepts from community sync (default:
  // every category, so an upgrade with this unset syncs exactly as before).
  categories: SegmentCategory[];
  // Count of currently-active (synced) community patterns per category.
  categoryBreakdown: Record<string, number>;
  // Kill switch: false keeps synced patterns out of matching while they stay on the instance and keep syncing.
  communityPatternsMatchingEnabled: boolean;
  // Sync-history copies kept, 1 to 3.
  communitySnapshotsKeep: number;
}

interface CommunitySyncSummary {
  inserted: number;
  updated: number;
  deleted: number;
  skipped: number;
  errors: number;
  // Entries not inserted/updated because their category is not accepted.
  filtered?: number;
  manifest_version?: number | string | null;
  fetched_at?: string;
}

export async function getCommunitySyncSettings(): Promise<CommunitySyncSettings> {
  return apiRequest<CommunitySyncSettings>('/settings/community-sync');
}

export async function updateCommunitySyncSettings(args: {
  enabled?: boolean;
  cron?: string;
  categories?: SegmentCategory[];
  communityPatternsMatchingEnabled?: boolean;
  communitySnapshotsKeep?: number;
}): Promise<CommunitySyncSettings> {
  return apiRequest<CommunitySyncSettings>('/settings/community-sync', {
    method: 'PUT',
    body: args,
  });
}

export async function triggerCommunitySync(): Promise<CommunitySyncSummary> {
  return apiRequest<CommunitySyncSummary>('/community-patterns/sync', {
    method: 'POST',
  });
}

export async function getCommunitySyncStatus(): Promise<CommunitySyncSettings> {
  return apiRequest<CommunitySyncSettings>('/community-patterns/sync-status');
}

export async function purgeAllCommunityPatterns(): Promise<{ deleted: number }> {
  return apiRequest<{ deleted: number }>('/community-patterns/all', {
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
