import type { DropdownMenuItem } from '../components/DropdownMenu';
import type { ProcessingMode } from '../api/types';
import { sentenceCase } from './format';

interface MenuCopy { subtitle: string; tooltip: string }

interface ReprocessMenuCopy {
  reprocess: MenuCopy;
  full: MenuCopy;
  redetect: MenuCopy;
}

// Both actions refresh the source audio while pass-through is active.
const PASSTHROUGH_COPY: MenuCopy = {
  subtitle: 'Pass-through: refresh audio',
  tooltip: 'Refresh audio without transcription or ad detection. Turn off pass-through first to process the episode.',
};

const DEFAULT_COPY: ReprocessMenuCopy = {
  reprocess: {
    subtitle: 'Use patterns + AI',
    tooltip: 'Use learned patterns + AI analysis',
  },
  full: {
    subtitle: 'Skip patterns, AI only',
    tooltip: 'Skip patterns; AI analyzes everything fresh',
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
    subtitle: 'Marks, patterns + pass 1 LLM',
    tooltip: 'Also run pass 1 LLM detection despite SponsorBlock marks',
  },
  redetect: {
    subtitle: 'Keep transcript, add pass 1 LLM',
    tooltip: 'Keep the transcript and run pass 1 LLM detection on it',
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
  llm: 'Re-detect ads',
  chapters: 'Chapter regeneration',
  passthrough: 'Passthrough',
};

// An unknown future mode still reads as words, not a raw key.
export function reprocessModeLabel(mode: string): string {
  return REPROCESS_MODE_LABELS[mode] ?? sentenceCase(mode.replace(/_/g, ' '));
}

export type ReprocessMenuMode = 'reprocess' | 'full' | 'recut' | 'llm';

// Modes with LLM ad detection disabled server-side; retrying detection 409s.
const REDETECT_OFF_LABELS: Partial<Record<ProcessingMode, string>> = {
  skip_detection: 'skip ad detection',
  cue_only: 'cue-only',
};

// Why Re-detect is off for a feed mode, or undefined when it can run.
export function redetectOffTooltip(mode?: ProcessingMode): string | undefined {
  if (mode === 'passthrough') return 'Ad detection is off in pass-through mode';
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
  // undefined means unknown (list rows): offer Re-detect and let the server reject a missing transcript.
  transcriptAvailable?: boolean;
}

// One definition for the episode page and the row menu so labels, order and rules cannot drift.
export function reprocessMenuItems(
  ctx: ReprocessMenuContext,
  modes: readonly ReprocessMenuMode[],
): ReprocessMenuItem[] {
  const copy = reprocessMenuCopy(ctx.feedType, ctx.llmEnabled);
  const passthrough = ctx.processingMode === 'passthrough';
  const offTooltip = redetectOffTooltip(ctx.processingMode);
  const items: Record<ReprocessMenuMode, ReprocessMenuItem | null> = {
    reprocess: {
      title: ctx.neverProcessed ? 'Process' : REPROCESS_MODE_LABELS.reprocess,
      ...(passthrough ? PASSTHROUGH_COPY : copy.reprocess),
      mode: 'reprocess',
    },
    full: {
      title: REPROCESS_MODE_LABELS.full,
      ...(passthrough ? PASSTHROUGH_COPY : copy.full),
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
  };
  return (['reprocess', 'full', 'recut', 'llm'] as const)
    .filter((m) => modes.includes(m))
    .map((m) => items[m])
    .filter((i): i is ReprocessMenuItem => i !== null);
}
