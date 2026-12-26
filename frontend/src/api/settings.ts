import { apiRequest, apiFileRequest } from './client';
import { downloadBlob } from './history';
import type { SavedAffectedRuns } from './providers';
import { Settings, ClaudeModel, WhisperModel, SystemStatus, UpdateSettingsPayload, RetentionSettings, ProcessingTimeouts, ReplacementAudio, WhisperCapacity, ProviderSlot, QueueAdmission, PodpingCheck, ChangelogResponse, HealthResponse, ReviewerAudioProbe, SLOT_PRIMARY } from './types';

export async function getSettings(): Promise<Settings> {
  return apiRequest<Settings>('/settings');
}

export interface UpdateSettingsResult {
  message: string;
  accountChanged?: boolean;
  affectedRuns?: SavedAffectedRuns;
}

export async function updateSettings(settings: UpdateSettingsPayload): Promise<UpdateSettingsResult> {
  return apiRequest<UpdateSettingsResult>('/settings/ad-detection', {
    method: 'PUT',
    body: settings,
  });
}

export const testReviewerAudio = () =>
  apiRequest<ReviewerAudioProbe>('/settings/reviewer-audio/test', { method: 'POST', body: {} });

export async function resetSettings(): Promise<{ message: string }> {
  return apiRequest<{ message: string }>('/settings/ad-detection/reset', {
    method: 'POST',
  });
}

export async function resetPrompts(): Promise<{ message: string }> {
  return apiRequest<{ message: string }>('/settings/prompts/reset', {
    method: 'POST',
  });
}

export type PromptName = 'system' | 'verification' | 'review' | 'resurrect' | 'chapter' | 'pattern_cleanup';

export async function resetPrompt(name: PromptName): Promise<{ value: string; isDefault: boolean }> {
  return apiRequest<{ value: string; isDefault: boolean }>(`/settings/prompts/${name}/reset`, {
    method: 'POST',
  });
}

export async function regenerateFeedKey(): Promise<{ feedAuthKey: string }> {
  return apiRequest<{ feedAuthKey: string }>('/settings/feed-auth/regenerate-key', {
    method: 'POST',
  });
}

export interface ProviderBudget {
  enabled: boolean;
  dailyLimitMicrousd: number;
  maxReservations: number;
  unknownCost: 'deny' | 'allow' | 'reserve';
  unknownReserveMicrousd: number;
  dailyLimit: string;
  unknownReserve: string;
  displayCurrency: string;
  fxRate: {
    localPerUsd: string;
    source: string;
    sourceDate: string | null;
    fetchedAt: string | null;
  };
  status: {
    provider: string;
    spentMicrousd: number;
    reservedMicrousd: number;
    activeReservations: number;
  };
}

interface ProviderBudgetUpdate {
  enabled: boolean;
  maxReservations: number;
  unknownCost: 'deny' | 'allow' | 'reserve';
  displayCurrency?: string;
  dailyLimit?: string;
  unknownReserve?: string;
  dailyLimitMicrousd?: number;
  unknownReserveMicrousd?: number;
}

export interface CurrencyOption {
  code: string;
  name: string;
}

export interface ProviderBudgetRate {
  currency: string;
  localPerUsd: string;
  source: string;
  sourceDate: string | null;
  dailyLimit: string;
  unknownReserve: string;
}

export async function getProviderBudget(): Promise<ProviderBudget> {
  return apiRequest<ProviderBudget>('/settings/provider-budget');
}

export async function updateProviderBudget(
  settings: ProviderBudgetUpdate,
): Promise<ProviderBudget> {
  return apiRequest<ProviderBudget>('/settings/provider-budget', {
    method: 'PUT',
    body: settings,
  });
}

export async function getProviderBudgetCurrencies(): Promise<CurrencyOption[]> {
  const result = await apiRequest<{ currencies: CurrencyOption[] }>('/settings/provider-budget/currencies', { skipRetry: true });
  return result.currencies;
}

export async function getProviderBudgetRate(
  currency: string, fromCurrency?: string, dailyLimit?: string, unknownReserve?: string,
  fromRate?: string,
): Promise<ProviderBudgetRate> {
  const params = new URLSearchParams();
  if (fromCurrency) params.set('from', fromCurrency);
  if (dailyLimit !== undefined) params.set('dailyLimit', dailyLimit);
  if (unknownReserve !== undefined) params.set('unknownReserve', unknownReserve);
  if (fromRate) params.set('fromRate', fromRate);
  const suffix = params.size ? `?${params}` : '';
  return apiRequest<ProviderBudgetRate>(`/settings/provider-budget/rate/${encodeURIComponent(currency)}${suffix}`);
}

// slot='secondary' previews the given provider type's catalog using the
// secondary slot's own credentials/base URL instead of the primary slot's;
// slot='failover' (#806) does the same for the failover LLM account.
export async function getModels(provider?: string, slot?: ProviderSlot | 'failover'): Promise<ClaudeModel[]> {
  const params = new URLSearchParams();
  if (provider) params.set('provider', provider);
  if (slot) params.set('slot', slot);
  const suffix = params.size ? `?${params}` : '';
  const response = await apiRequest<{ models: ClaudeModel[] }>(`/settings/models${suffix}`);
  return response.models;
}

// One query key shape for a stage's catalog, so a refresh can invalidate the
// slot it rebuilt instead of the whole ['models'] prefix.
export function modelsQueryOptionsFor(provider: string, slot: ProviderSlot | 'failover') {
  return {
    queryKey: ['models', provider, slot] as const,
    queryFn: () => getModels(provider, slot),
  };
}

export async function getWhisperCapacity(): Promise<WhisperCapacity> {
  return apiRequest<WhisperCapacity>('/settings/whisper/capacity');
}

export async function getWhisperModels(): Promise<WhisperModel[]> {
  const response = await apiRequest<{ models: WhisperModel[] }>('/settings/whisper-models');
  return response.models;
}

/** Rebuilds the client for one slot and returns that slot's catalog. */
export async function refreshModels(
  slot?: ProviderSlot,
): Promise<{ models: ClaudeModel[]; count: number }> {
  return apiRequest<{ models: ClaudeModel[]; count: number }>('/settings/models/refresh', {
    method: 'POST',
    body: { slot: slot ?? SLOT_PRIMARY },
  });
}

export async function getSystemStatus(options: { probe?: boolean } = {}): Promise<SystemStatus> {
  return apiRequest<SystemStatus>(options.probe ? '/system/status?probe=1' : '/system/status');
}

export async function getHealth(): Promise<HealthResponse> {
  return apiRequest<HealthResponse>('/health');
}

export async function getChangelog(params?: { since?: string; limit?: number }): Promise<ChangelogResponse> {
  const query = new URLSearchParams();
  if (params?.since) query.set('since', params.since);
  if (params?.limit) query.set('limit', String(params.limit));
  const qs = query.toString();
  return apiRequest<ChangelogResponse>(`/changelog${qs ? `?${qs}` : ''}`);
}

export async function requestPodpingCheck(): Promise<PodpingCheck> {
  return apiRequest<PodpingCheck>('/system/podping/check', { method: 'POST' });
}

export async function checkpointDatabase(): Promise<{
  busy: boolean;
  logPages: number;
  checkpointedPages: number;
  durationMs: number;
}> {
  return apiRequest('/system/database/checkpoint', { method: 'POST' });
}

interface ProcessingAdmission {
  paused: boolean;
  activeRuns: number;
  queuedEpisodes: number;
}

export async function getProcessingAdmission(): Promise<ProcessingAdmission> {
  return apiRequest('/status/processing-admission');
}

export async function setProcessingAdmission(paused: boolean): Promise<ProcessingAdmission> {
  return apiRequest('/status/processing-admission', {
    method: 'PUT', body: { paused },
  });
}

export async function runCleanup(): Promise<{ message: string; episodesRemoved: number; spaceFreedMb: number }> {
  return apiRequest<{ message: string; episodesRemoved: number; spaceFreedMb: number }>('/system/cleanup', {
    method: 'POST',
  });
}

// Processing Queue

export interface ProcessingEpisode {
  episodeId: string;
  slug: string;
  title: string;
  podcast: string;
  startedAt: string | null;
  /** Pipeline stage for the active job, or 'queued' while waiting its turn. */
  stage?: string | null;
  queuedAt?: string | null;
  /** 1-based position in the pending queue (queued entries only). */
  queuePosition?: number;
  /** Size of the whole backlog, which can exceed the rows the API returns. */
  queueTotal?: number;
  priority?: number | null;
  /** Processing lane; a stream is a preview run with its own slots. */
  lane?: 'main' | 'light' | 'stream';
  /** Why the row is not admitted yet. Absent on builds that do not report it. */
  admission?: QueueAdmission | null;
}

export async function getProcessingEpisodes(params?: {
  queueOffset?: number;
  queueLimit?: number;
}): Promise<ProcessingEpisode[]> {
  const search = new URLSearchParams();
  if (params?.queueOffset) search.set('offset', String(params.queueOffset));
  if (params?.queueLimit) search.set('limit', String(params.queueLimit));
  const qs = search.toString();
  return apiRequest<ProcessingEpisode[]>(`/episodes/processing${qs ? `?${qs}` : ''}`);
}

export interface PendingRecut {
  slug: string;
  episodeId: string;
  title: string;
  podcast: string;
  pendingSince?: string;
  /** An apply would queue this row now: its recut inputs exist and no run
      of its own is queued or underway. */
  recutReady: boolean;
  /** The episode's own queued or running pass will apply the decisions. */
  inFlight: boolean;
}

/** Episodes holding review decisions that are not in the audio yet.
 *  `slug` scopes the list to one feed. */
export async function getPendingRecuts(slug?: string): Promise<{
  count: number; episodes: PendingRecut[];
}> {
  const query = slug ? `?slug=${encodeURIComponent(slug)}` : '';
  return apiRequest(`/episodes/pending-recuts${query}`);
}

/** Apply every pending episode once, or one feed's when `slug` is given. */
export async function applyPendingRecuts(slug?: string): Promise<{
  queued: number; skipped: number; chaptersRebuilding: number;
}> {
  return apiRequest('/episodes/pending-recuts/apply', {
    method: 'POST',
    body: slug ? { slug } : {},
  });
}

export interface ApprovalEpisodeRow {
  slug: string;
  episodeId: string;
  title: string;
  podcast: string;
  pendingSince?: string;
  adCount: number;
  pendingReviewCount: number;
}

export interface ApprovalEpisodeList {
  count: number;
  episodes: ApprovalEpisodeRow[];
}

/** Episodes waiting for manual approval. `slug` scopes the list to one feed. */
export async function getAwaitingApproval(params?: {
  slug?: string; limit?: number; offset?: number;
}): Promise<ApprovalEpisodeList> {
  const search = new URLSearchParams();
  if (params?.slug) search.set('slug', params.slug);
  if (params?.limit) search.set('limit', String(params.limit));
  if (params?.offset) search.set('offset', String(params.offset));
  const qs = search.toString();
  return apiRequest(`/episodes/awaiting-approval${qs ? `?${qs}` : ''}`);
}

export async function approveAwaitingEpisodes(
  episodes: { slug: string; episodeId: string }[],
): Promise<{ approved: number; skipped: number }> {
  return apiRequest('/episodes/awaiting-approval/approve', { method: 'POST', body: { episodes } });
}

/** Query keys to invalidate after an approval changes what is served. */
export const APPROVAL_INVALIDATE_KEYS = [
  'awaiting-approval', 'held-episodes', 'episodes', 'episode', 'feeds', 'feed',
] as const;

/** Episodes that hold detections needing review. */
export async function getHeldEpisodes(params?: {
  limit?: number; offset?: number;
}): Promise<ApprovalEpisodeList> {
  const search = new URLSearchParams();
  if (params?.limit) search.set('limit', String(params.limit));
  if (params?.offset) search.set('offset', String(params.offset));
  const qs = search.toString();
  return apiRequest(`/episodes/held${qs ? `?${qs}` : ''}`);
}

export async function cancelProcessing(slug: string, episodeId: string): Promise<{ message: string }> {
  return apiRequest<{ message: string }>(`/feeds/${slug}/episodes/${episodeId}/cancel`, {
    method: 'POST',
  });
}

export async function cancelAllProcessing(): Promise<{
  message: string; activeRequested: number; queueRowsClosed: number; displayEntriesRemoved: number;
}> {
  return apiRequest('/episodes/processing/cancel-all', { method: 'POST' });
}

/** Pass `priority` to set an exact value, or `delta` to nudge the stored one. */
export async function setQueuePriority(
  slug: string, episodeId: string, change: { priority?: number; delta?: number },
): Promise<{ message: string; priority: number }> {
  return apiRequest<{ message: string; priority: number }>(
    `/feeds/${slug}/episodes/${episodeId}/queue-priority`,
    { method: 'POST', body: change },
  );
}

export async function getRetention(): Promise<RetentionSettings> {
  return apiRequest<RetentionSettings>('/settings/retention');
}

export async function updateRetention(
  days: number,
  originalDays?: number,
  unfetched?: Pick<RetentionSettings, 'unfetchedRetentionDays' | 'fetchedRetentionGraceDays'>,
): Promise<RetentionSettings> {
  const body: {
    retentionDays: number;
    originalRetentionDays?: number;
    unfetchedRetentionDays?: number;
    fetchedRetentionGraceDays?: number;
  } = {
    retentionDays: days,
    ...unfetched,
  };
  if (originalDays !== undefined) {
    body.originalRetentionDays = originalDays;
  }
  return apiRequest<RetentionSettings>('/settings/retention', {
    method: 'PUT',
    body,
  });
}

export async function getAudioSettings(): Promise<{ keepOriginalAudio: boolean }> {
  return apiRequest<{ keepOriginalAudio: boolean }>('/settings/audio');
}

export async function updateAudioSettings(keepOriginalAudio: boolean): Promise<{ keepOriginalAudio: boolean }> {
  return apiRequest('/settings/audio', { method: 'PUT', body: { keepOriginalAudio } });
}

export async function getProcessingTimeouts(): Promise<ProcessingTimeouts> {
  return apiRequest<ProcessingTimeouts>('/settings/processing-timeouts');
}

export async function updateProcessingTimeouts(
  softTimeoutSeconds: number,
  hardTimeoutSeconds: number,
): Promise<{ softTimeoutSeconds: number; hardTimeoutSeconds: number }> {
  return apiRequest('/settings/processing-timeouts', {
    method: 'PUT',
    body: { softTimeoutSeconds, hardTimeoutSeconds },
  });
}

// Webhook types

export interface Webhook {
  id: string;
  url: string;
  events: string[];
  enabled: boolean;
  payloadTemplate: string | null;
  contentType: string;
}

export interface WebhookPayload {
  url: string;
  events: string[];
  enabled: boolean;
  secret?: string;
  payloadTemplate?: string | null;
  contentType?: string;
}

interface TemplateValidationResult {
  valid: boolean;
  preview: string;
  error: string | null;
}

// Data Management

// Omit slugs to export all feeds; pass a list to export only those feeds.
export async function exportOpml(
  mode: 'original' | 'modified' = 'original',
  slugs?: string[],
  address: 'local' | 'remote' = 'local',
): Promise<void> {
  const fallback = mode === 'modified' ? 'minuspod-feeds-modified.opml' : 'minuspod-feeds.opml';
  const suffix = address === 'remote' ? '&address=remote' : '';
  const { blob, filename } = await apiFileRequest(`/feeds/export-opml?mode=${mode}${suffix}`, {
    method: slugs === undefined ? 'GET' : 'POST',
    body: slugs === undefined ? undefined : { slugs },
    fallbackFilename: fallback,
  });
  downloadBlob(blob, filename);
}

export async function downloadBackup(encrypted = true): Promise<void> {
  const { blob, filename } = await apiFileRequest(
    `/system/backup?encrypted=${encrypted ? 'true' : 'false'}`,
    { fallbackFilename: encrypted ? 'minuspod-backup.db.enc' : 'minuspod-backup.db' },
  );
  downloadBlob(blob, filename);
}

export async function downloadConfig(): Promise<void> {
  const { blob, filename } = await apiFileRequest('/system/config-export', {
    fallbackFilename: 'minuspod-config.json',
  });
  downloadBlob(blob, filename);
}

export async function downloadDiagnostics(start: string, end: string): Promise<void> {
  const query = new URLSearchParams({ start, end }).toString();
  const { blob, filename } = await apiFileRequest(`/system/diagnostic-export?${query}`, {
    fallbackFilename: 'minuspod-diagnostics.json',
  });
  downloadBlob(blob, filename);
}

// Scheduled DB backups

export interface DatabaseBackupSettings {
  enabled: boolean;
  cron: string;
  dest: string;
  effectiveDest: string;
  destWritable: boolean;
  destError: string | null;
  keepCount: number;
  lastRun: string | null;
  lastError: string | null;
  lastSummary: string | null;
}

interface DatabaseBackupRunSummary {
  path: string;
  sizeBytes: number;
  durationMs: number;
  mode: string;
  keepCount: number;
  prunedCount: number;
  finishedAt: string;
}

export async function getDatabaseBackupSettings(): Promise<DatabaseBackupSettings> {
  return apiRequest<DatabaseBackupSettings>('/settings/db-backup');
}

export async function updateDatabaseBackupSettings(
  args: Partial<Pick<DatabaseBackupSettings, 'enabled' | 'cron' | 'dest' | 'keepCount'>>,
): Promise<DatabaseBackupSettings> {
  return apiRequest<DatabaseBackupSettings>('/settings/db-backup', {
    method: 'PUT',
    body: args,
  });
}

interface OfflineQueueSettings {
  enabled: boolean;
  ttlHours: number;
  deferredCount: number;
}

export async function getOfflineQueueSettings(): Promise<OfflineQueueSettings> {
  return apiRequest<OfflineQueueSettings>('/settings/offline-queue');
}

export async function updateOfflineQueueSettings(
  args: Partial<Pick<OfflineQueueSettings, 'enabled' | 'ttlHours'>>,
): Promise<OfflineQueueSettings> {
  return apiRequest<OfflineQueueSettings>('/settings/offline-queue', {
    method: 'PUT',
    body: args,
  });
}

interface RateLimitHoldSettings {
  enabled: boolean;
  /** ISO timestamp until which new queue claims pause, or null when idle. */
  holdUntil: string | null;
  /** Provider usage/limit endpoint the hold probe checks first; empty when unset. */
  llmUsageUrl: string;
  /** Minutes between hold probes; 0 disables probing. */
  rateLimitProbeMinutes: number;
}

export async function getRateLimitHoldSettings(): Promise<RateLimitHoldSettings> {
  return apiRequest<RateLimitHoldSettings>('/settings/rate-limit-hold');
}

export async function updateRateLimitHoldSettings(
  args: Partial<Pick<RateLimitHoldSettings, 'enabled' | 'llmUsageUrl' | 'rateLimitProbeMinutes'>>,
): Promise<RateLimitHoldSettings> {
  return apiRequest<RateLimitHoldSettings>('/settings/rate-limit-hold', {
    method: 'PUT',
    body: args,
  });
}

// Lift active holds without turning the feature off (e.g. after a model swap).
export async function resetRateLimitHold(): Promise<RateLimitHoldSettings> {
  return apiRequest<RateLimitHoldSettings>('/settings/rate-limit-hold/reset', {
    method: 'POST',
  });
}

export type ScheduleDay = 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat' | 'sun';

export interface ProcessingScheduleSettings {
  enabled: boolean;
  /** Window start, HH:MM in the instance time zone. */
  start: string;
  /** Window end, HH:MM; at or before start it runs past midnight. */
  end: string;
  /** Days a window starts on, in week order. */
  days: ScheduleDay[];
  timezone: string;
  /** True when the schedule is off or the window is open now. */
  open: boolean;
  /** ISO timestamp of the next open or close, or null when it never changes. */
  nextChangeAt: string | null;
}

export async function getProcessingSchedule(): Promise<ProcessingScheduleSettings> {
  return apiRequest<ProcessingScheduleSettings>('/settings/processing-schedule');
}

export async function updateProcessingSchedule(
  args: Partial<Pick<ProcessingScheduleSettings, 'enabled' | 'start' | 'end' | 'days'>>,
): Promise<ProcessingScheduleSettings> {
  return apiRequest<ProcessingScheduleSettings>('/settings/processing-schedule', {
    method: 'PUT',
    body: args,
  });
}

export async function runDatabaseBackupNow(): Promise<DatabaseBackupRunSummary> {
  return apiRequest<DatabaseBackupRunSummary>('/system/db-backup/run', {
    method: 'POST',
    skipRetry: true,
  });
}

// Webhooks

export async function getWebhooks(): Promise<Webhook[]> {
  const response = await apiRequest<{ webhooks: Webhook[] }>('/settings/webhooks');
  return response.webhooks;
}

export async function createWebhook(payload: WebhookPayload): Promise<Webhook> {
  return apiRequest<Webhook>('/settings/webhooks', { method: 'POST', body: payload });
}

export async function updateWebhook(id: string, payload: Partial<WebhookPayload>): Promise<Webhook> {
  return apiRequest<Webhook>(`/settings/webhooks/${id}`, { method: 'PUT', body: payload });
}

export async function deleteWebhook(id: string): Promise<{ message: string }> {
  return apiRequest<{ message: string }>(`/settings/webhooks/${id}`, { method: 'DELETE' });
}

export interface WebhookTestResult {
  success: boolean;
  results: { event: string; delivered: boolean; templateFallback: boolean }[];
  message: string;
}

export async function testWebhook(id: string): Promise<WebhookTestResult> {
  return apiRequest<WebhookTestResult>(`/settings/webhooks/${id}/test`, { method: 'POST' });
}

export async function validateTemplate(template: string): Promise<TemplateValidationResult> {
  return apiRequest<TemplateValidationResult>('/settings/webhooks/validate-template', {
    method: 'POST',
    body: { template },
  });
}

// Notification timezone

interface NotificationTimezoneSettings {
  timezone: string;
}

export async function getNotificationTimezone(): Promise<NotificationTimezoneSettings> {
  return apiRequest<NotificationTimezoneSettings>('/settings/notifications/timezone');
}

export async function updateNotificationTimezone(
  timezone: string,
): Promise<NotificationTimezoneSettings> {
  return apiRequest<NotificationTimezoneSettings>('/settings/notifications/timezone', {
    method: 'PUT',
    body: { timezone },
  });
}

// Email notifications

export interface EmailNotificationSettings {
  enabled: boolean;
  events: string[];
  smtpHost: string;
  smtpPort: number;
  smtpSecurity: 'none' | 'starttls' | 'ssl';
  smtpUsername: string;
  smtpPasswordConfigured: boolean;
  fromAddress: string;
  recipients: string;
}

export type EmailNotificationSettingsPayload =
  Partial<Omit<EmailNotificationSettings, 'smtpPasswordConfigured'>> & { smtpPassword?: string };

export async function getEmailNotificationSettings(): Promise<EmailNotificationSettings> {
  return apiRequest<EmailNotificationSettings>('/settings/notifications/email');
}

export async function updateEmailNotificationSettings(
  payload: EmailNotificationSettingsPayload,
): Promise<EmailNotificationSettings> {
  return apiRequest<EmailNotificationSettings>('/settings/notifications/email', {
    method: 'PUT',
    body: payload,
  });
}

export async function sendTestEmail(): Promise<{ success: boolean; message: string }> {
  return apiRequest<{ success: boolean; message: string }>('/settings/notifications/email/test', {
    method: 'POST',
    skipRetry: true,
  });
}

export async function getReplacementAudio(): Promise<ReplacementAudio> {
  return apiRequest<ReplacementAudio>('/settings/replacement-audio');
}

export async function uploadReplacementAudio(file: File): Promise<ReplacementAudio> {
  const body = new FormData();
  body.append('file', file);
  return apiRequest<ReplacementAudio>('/settings/replacement-audio', { method: 'POST', body });
}

export async function revertReplacementAudio(): Promise<ReplacementAudio> {
  return apiRequest<ReplacementAudio>('/settings/replacement-audio', { method: 'DELETE' });
}

export async function generateSbUserId(): Promise<{ sbUserId: string }> {
  return apiRequest('/settings/youtube/sb-user-id/generate', { method: 'POST' });
}

export async function getSbUserId(): Promise<{ sbUserId: string }> {
  return apiRequest('/settings/youtube/sb-user-id');
}
