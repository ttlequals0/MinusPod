export const BYTES_PER_MB = 1048576;

import type { ClaudeModel } from '../../api/types';
import { formatTimestamp, formatTokenCount } from '../../utils/format';

export function formatUptime(seconds: number): string {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

export function formatDuration(seconds?: number): string {
  if (!seconds) return '0:00';
  return formatTimestamp(seconds);
}

// "12.3K in / 456 out" for the episode-level spend summary.
export function formatTokenRange(inputTokens: number, outputTokens: number): string {
  return `${formatTokenCount(inputTokens)} in / ${formatTokenCount(outputTokens)} out`;
}

export function formatStorage(mb: number): string {
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  return `${mb.toFixed(1)} MB`;
}

export interface StageProviderSlots {
  detectionProvider: string;
  verificationProvider: string;
  chaptersProvider: string;
  reviewProvider: string;
}

// Disabling the secondary provider must not leave a stage pointed at an
// orphaned 'secondary' slot, so any stage on it falls back to 'primary'.
// Enabling never touches these values. It only unlocks the option.
export function reconcileStageSlotsForSecondaryToggle(
  enabled: boolean,
  slots: StageProviderSlots,
): StageProviderSlots {
  if (enabled) return slots;
  const toPrimary = (slot: string) => (slot === 'secondary' ? 'primary' : slot);
  return {
    detectionProvider: toPrimary(slots.detectionProvider),
    verificationProvider: toPrimary(slots.verificationProvider),
    chaptersProvider: toPrimary(slots.chaptersProvider),
    reviewProvider: toPrimary(slots.reviewProvider),
  };
}

export function formatModelLabel(model: ClaudeModel): string {
  if (model.inputCostPerMtok != null && model.outputCostPerMtok != null) {
    const fmtIn = model.inputCostPerMtok % 1 === 0
      ? model.inputCostPerMtok.toFixed(0) : model.inputCostPerMtok.toFixed(2);
    const fmtOut = model.outputCostPerMtok % 1 === 0
      ? model.outputCostPerMtok.toFixed(0) : model.outputCostPerMtok.toFixed(2);
    return `${model.name} ($${fmtIn} / $${fmtOut} per MTok)`;
  }
  return model.name;
}

// One line naming where the reviewer runs; the two passes differ only when both inherit.
export function describeReviewRoute(
  providers: string[],
  models: string[],
  labels: Record<string, string>,
): string {
  const one = (provider: string, model: string) =>
    `${labels[provider] ?? (provider || 'no provider')} ${model || '(no model chosen)'}`;
  const [p0, p1 = p0] = providers;
  const [m0, m1 = m0] = models;
  if (p0 === p1 && m0 === m1) return one(p0, m0);
  return `${one(p0, m0)} for detection, ${one(p1, m1)} for verification`;
}
