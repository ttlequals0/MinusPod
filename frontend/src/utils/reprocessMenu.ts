import type { DropdownMenuItem } from '../components/DropdownMenu';
import type { ProcessingMode } from '../api/types';
import { sentenceCase } from './format';

interface MenuCopy { subtitle: string; tooltip: string; title?: string }

interface ReprocessMenuCopy {
  reprocess: MenuCopy;
  full: MenuCopy;
  redetect: MenuCopy;
}

const DEFAULT_COPY: ReprocessMenuCopy = {
  reprocess: {
    subtitle: 'Use patterns + AI',
    tooltip: 'Use learned patterns + AI analysis',
  },
  full: {
    subtitle: 'Skip patterns, AI only',
    tooltip: 'Skip patterns and transcribe the audio again; AI analyzes everything fresh',
  },
  redetect: {
    subtitle: 'Keep transcript, re-cut',
    tooltip: 'Re-detect ads and re-cut from the existing transcript',
  },
};

const YOUTUBE_COPY: ReprocessMenuCopy = {
  reprocess: {
    subtitle: 'SponsorBlock marks + patterns',
    tooltip: 'Refresh SponsorBlock marks and captions. Learned patterns run, the LLM only when there are no marks.',
  },
  full: {
    title: 'Reprocess with AI',
    subtitle: 'Marks + AI, skip patterns',
    tooltip: 'Run AI detection on this episode even when SponsorBlock has marks. The audio is transcribed again and captions are not used. Learned patterns are skipped and the marks are still cut.',
  },
  redetect: {
    subtitle: 'Keep transcript, add AI detection',
    tooltip: 'Keep the transcript and run AI detection on it. SponsorBlock marks are still cut.',
  },
};

const NONE_COPY: ReprocessMenuCopy = {
  reprocess: {
    subtitle: 'Use patterns and the other model-free detectors',
    tooltip: 'Use learned patterns and the other model-free detectors',
  },
  full: {
    subtitle: 'Same as Reprocess while the LLM provider is set to None',
    tooltip: 'Same as Reprocess while the LLM provider is set to None',
  },
  redetect: DEFAULT_COPY.redetect,
};

const YOUTUBE_NONE_COPY: ReprocessMenuCopy = {
  reprocess: {
    subtitle: 'SponsorBlock marks + patterns',
    tooltip: 'Refresh SponsorBlock marks and captions. Learned patterns run.',
  },
  full: NONE_COPY.full,
  redetect: {
    subtitle: 'Keep transcript, re-cut',
    tooltip: 'Keep the transcript and re-run model-free detection',
  },
};

export function reprocessMenuCopy(feedType?: string, llmEnabled = true): ReprocessMenuCopy {
  if (!llmEnabled) return feedType === 'youtube' ? YOUTUBE_NONE_COPY : NONE_COPY;
  return feedType === 'youtube' ? YOUTUBE_COPY : DEFAULT_COPY;
}

// Titles shared by the Reprocess menus and the run notes; keys are the backend run-stats modes.
export const REPROCESS_MODE_LABELS: Record<string, string> = {
  reprocess: 'Reprocess',
  full: 'Full reprocess',
  recut: 'Recut audio',
  streaming: 'Streaming (fast)',
  llm: 'Re-detect ads',
  chapters: 'Chapter regeneration',
  passthrough: 'Passthrough',
};

// An unknown future mode still reads as words, not a raw key.
export function reprocessModeLabel(mode: string): string {
  return REPROCESS_MODE_LABELS[mode] ?? sentenceCase(mode.replace(/_/g, ' '));
}

export type ReprocessMenuMode = 'reprocess' | 'full' | 'recut' | 'llm' | 'streaming';

// Modes with LLM ad detection disabled server-side; retrying detection 409s.
const REDETECT_OFF_LABELS: Partial<Record<ProcessingMode, string>> = {
  passthrough: 'pass-through',
  skip_detection: 'skip ad detection',
  cue_only: 'cue-only',
};

// An explicit detection reprocess processes the episode even on a pass-through feed.
export const PASSTHROUGH_OVERRIDE_NOTE = "Overrides this feed's pass-through";

// Why Re-detect is off for a feed mode, or undefined when it can run. `liftsPassthrough` is true when the
// action is an explicit reprocess, or the episode was already processed by one, so pass-through does not apply.
export function redetectOffTooltip(mode?: ProcessingMode, liftsPassthrough = false): string | undefined {
  if (mode === 'passthrough' && liftsPassthrough) return undefined;
  const label = mode ? REDETECT_OFF_LABELS[mode] : undefined;
  return label ? `Ad detection is off because this feed runs in ${label} mode` : undefined;
}

// Items carry their mode; the caller binds the click so refs stay out of render.
export type ReprocessMenuItem = Omit<DropdownMenuItem, 'onClick'> & { mode: ReprocessMenuMode };

export interface ReprocessMenuContext {
  feedType?: string;
  llmEnabled: boolean;
  processingMode?: ProcessingMode;
  neverProcessed: boolean;
  hasOriginalAudio?: boolean;
  // undefined means unknown: offer Re-detect and let the server validate.
  transcriptAvailable?: boolean;
}

// Title of the full-reprocess item for this feed type and LLM state.
export function fullReprocessTitle(feedType?: string, llmEnabled = true): string {
  return reprocessMenuCopy(feedType, llmEnabled).full.title ?? REPROCESS_MODE_LABELS.full;
}

// One definition for the episode page and the row menu so labels, order and rules cannot drift.
export function reprocessMenuItems(
  ctx: ReprocessMenuContext,
  modes: readonly ReprocessMenuMode[],
): ReprocessMenuItem[] {
  const copy = reprocessMenuCopy(ctx.feedType, ctx.llmEnabled);
  const offTooltip = redetectOffTooltip(ctx.processingMode, true);
  const items: Record<ReprocessMenuMode, ReprocessMenuItem | null> = {
    reprocess: {
      title: ctx.neverProcessed ? 'Process' : REPROCESS_MODE_LABELS.reprocess,
      subtitle: copy.reprocess.subtitle,
      tooltip: copy.reprocess.tooltip,
      mode: 'reprocess',
    },
    full: {
      title: fullReprocessTitle(ctx.feedType, ctx.llmEnabled),
      subtitle: copy.full.subtitle,
      tooltip: copy.full.tooltip,
      mode: 'full',
    },
    recut: ctx.hasOriginalAudio ? {
      title: REPROCESS_MODE_LABELS.recut,
      subtitle: 'Apply edits, no AI',
      tooltip: 'Re-cut the original audio from your current ad edits (no transcription or AI)',
      mode: 'recut',
    } : null,
    llm: ctx.transcriptAvailable === false ? null : {
      title: REPROCESS_MODE_LABELS.llm,
      subtitle: copy.redetect.subtitle,
      disabled: !!offTooltip,
      tooltip: offTooltip ?? copy.redetect.tooltip,
      mode: 'llm',
    },
    streaming: {
      title: REPROCESS_MODE_LABELS.streaming,
      subtitle: 'Live cut preview, published after',
      tooltip: 'Stream the ad-cut audio live while it processes (chunked pipeline); the published episode follows when done',
      mode: 'streaming',
    },
  };
  return (['reprocess', 'full', 'recut', 'llm', 'streaming'] as const)
    .filter((m) => modes.includes(m))
    .map((m) => items[m])
    .filter((i): i is ReprocessMenuItem => i !== null);
}
