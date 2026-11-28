import { sentenceCase } from './format';

interface MenuCopy { subtitle: string; tooltip: string }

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
    tooltip: 'Skip pattern DB, AI analyzes everything fresh',
  },
  redetect: {
    subtitle: 'Keep transcript, re-cut',
    tooltip: 'Re-run ad detection and re-cut using the existing transcript (skips re-transcription)',
  },
};

const YOUTUBE_COPY: ReprocessMenuCopy = {
  reprocess: {
    subtitle: 'SponsorBlock marks + patterns',
    tooltip: 'Refresh SponsorBlock marks and captions. Learned patterns run, the LLM only when there are no marks.',
  },
  full: {
    subtitle: 'Marks, patterns + pass 1 LLM',
    tooltip: 'Also run pass 1 LLM detection even though SponsorBlock has marks',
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
