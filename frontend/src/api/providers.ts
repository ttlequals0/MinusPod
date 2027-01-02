import { apiRequest } from './client';
import type { LlmProvider, ProviderSlot, WhisperHealthProbe } from './types';

// 'secondary' and the two failover accounts have no dedicated
// /settings/providers/<name> REST surface (unlike the others): their keys
// save/clear through PUT /settings and their tests hit test-connection directly.
export type ProviderName =
  | 'anthropic' | 'openai' | 'openrouter' | 'whisper' | 'ollama' | 'typesafe' | 'systemone-compatible' | 'secondary'
  | 'failover' | 'failover-whisper';

export interface ProviderStatus {
  configured: boolean;
  source: 'db' | 'env' | 'none';
  baseUrl?: string;
  model?: string;
  headerNames?: string[];
}

export interface ProvidersResponse {
  cryptoReady: boolean;
  anthropic: ProviderStatus;
  openai: ProviderStatus;
  openrouter: ProviderStatus;
  whisper: ProviderStatus;
  ollama: ProviderStatus;
  typesafe: ProviderStatus;
  'systemone-compatible': ProviderStatus;
}

interface ProviderUpdatePayload {
  apiKey?: string | null;
  baseUrl?: string;
  model?: string;
  headers?: Record<string, string | null>;
}

export interface ProviderTestResult {
  ok: boolean;
  error?: string;
  detail?: string;
  validation?: 'model_catalog';
  inferenceChecked?: boolean;
}

export function listProviders() {
  return apiRequest<ProvidersResponse>('/settings/providers');
}

export function updateProvider(name: ProviderName, payload: ProviderUpdatePayload) {
  return apiRequest<ProviderStatus>(`/settings/providers/${name}`, {
    method: 'PUT',
    body: payload,
  });
}

export function clearProvider(name: ProviderName) {
  return apiRequest<ProviderStatus>(`/settings/providers/${name}`, {
    method: 'DELETE',
  });
}

// Work still bound to an account a pending save would replace, read before
// that save.
export interface AffectedRun {
  runId: string;
  slug: string;
  episodeId: string;
  title: string;
  podcastTitle: string;
  state: string;
  slot: ProviderSlot;
  provider: LlmProvider | null;
  phases: string[];
  // Present on a save response: what that save did with this run.
  action?: 'requeue' | 'cancel';
}

export interface AffectedRuns {
  count: number;
  runs: AffectedRun[];
}

// What a save did with the runs its change stranded; the preflight carries no counts.
export interface SavedAffectedRuns extends AffectedRuns {
  cancelled: number;
  requeued: number;
}

interface AffectedRunsResponse {
  slot: ProviderSlot;
  accountId: string | null;
  affectedRuns?: AffectedRuns;
}

// The pending endpoint or provider values of the save, keyed like its payload.
export type PendingAccountChange = Record<string, string>;

export async function getAffectedRuns(slot: ProviderSlot, pending: PendingAccountChange = {}): Promise<AffectedRuns> {
  const query = new URLSearchParams(pending).toString();
  const res = await apiRequest<AffectedRunsResponse>(
    `/settings/providers/${slot}/affected-runs${query ? `?${query}` : ''}`);
  return res.affectedRuns ?? { count: 0, runs: [] };
}

export function testProvider(name: ProviderName) {
  return apiRequest<ProviderTestResult>(`/settings/providers/${name}/test`, {
    method: 'POST',
  });
}

export interface ConnectionTestResult {
  ok: boolean;
  reachable: boolean;
  status?: number;
  detail: string;
  validation?: 'model_catalog';
  inferenceChecked?: boolean;
  // whisper only, present when ok is true.
  health?: WhisperHealthProbe;
}

// Connection tests send the values currently in the form (saved or not) so
// the user can probe an endpoint before committing it. The stored API key is
// only sent by the backend when the tested URL matches the saved base URL.
export function testWhisperConnection(baseUrl: string, model: string, skipFlacCompression: boolean) {
  return apiRequest<ConnectionTestResult>('/settings/providers/whisper/test-connection', {
    method: 'POST',
    body: { baseUrl, model, skipFlacCompression },
  });
}

// baseUrl applies to the configurable providers (openai, ollama); anthropic
// and openrouter have fixed public endpoints and ignore the body.
export function testLlmConnection(
  name: 'openai' | 'ollama' | 'anthropic' | 'openrouter' | 'typesafe' | 'systemone-compatible',
  baseUrl?: string,
) {
  return apiRequest<ConnectionTestResult>(`/settings/providers/${name}/test-connection`, {
    method: 'POST',
    body: baseUrl === undefined ? {} : { baseUrl },
  });
}

// Probes the secondary provider slot using its saved key; provider and
// baseUrl override the saved type/base URL so an unsaved draft (a changed
// type dropdown, an edited base URL) can be tested before Save.
export function testSecondaryProviderConnection(provider?: LlmProvider | '', baseUrl?: string) {
  const body: Record<string, string> = {};
  if (provider) body.provider = provider;
  if (baseUrl !== undefined) body.baseUrl = baseUrl;
  return apiRequest<ConnectionTestResult>('/settings/providers/secondary/test-connection', {
    method: 'POST',
    body,
  });
}

// Probes the failover LLM account (#806) using its saved key; provider and
// baseUrl override the saved type/base URL, same unsaved-draft pattern as
// testSecondaryProviderConnection above.
export function testFailoverProviderConnection(provider?: LlmProvider | '', baseUrl?: string) {
  const body: Record<string, string> = {};
  if (provider) body.provider = provider;
  if (baseUrl !== undefined) body.baseUrl = baseUrl;
  return apiRequest<ConnectionTestResult>('/settings/providers/failover/test-connection', {
    method: 'POST',
    body,
  });
}

// Probes the failover Whisper account (#806); same unsaved-draft contract
// as testWhisperConnection, against the failover-whisper endpoint.
export function testFailoverWhisperConnection(baseUrl: string, model: string, skipFlacCompression: boolean) {
  return apiRequest<ConnectionTestResult>('/settings/providers/failover-whisper/test-connection', {
    method: 'POST',
    body: { baseUrl, model, skipFlacCompression },
  });
}

// Uses the saved credentials only; unsaved drafts must be saved first.
export function testPodcastIndex() {
  return apiRequest<ConnectionTestResult>('/settings/podcast-index/test', {
    method: 'POST',
  });
}
