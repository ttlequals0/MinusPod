import type { ProcessingMode } from '../../api/types';
import { LLM_DISABLED_REASON } from '../settings/LlmGate';

// Hint shown below a processing-mode select; warning marks modes that can cut real audio.
export const PROCESSING_MODE_HINTS: Record<ProcessingMode, { text: string; warning: boolean }> = {
  standard: {
    text: 'Detects ads with the model and cuts them out. The default for most feeds.',
    warning: false,
  },
  keep_content: {
    text: 'Removes everything the model does not mark as show content. For feeds with '
      + 'unrecognizable inserted ads. Safety checks revert to normal removal when the '
      + 'labeling looks off, but they can miss a single mislabeled stretch and cut real '
      + 'audio. Check each episode.',
    warning: true,
  },
  skip_detection: {
    text: 'Episodes are still transcribed and get chapters and a transcript, but nothing '
      + 'is scanned for ads and nothing is cut. For ad-free shows; skips the ad '
      + 'detection cost.',
    warning: false,
  },
  passthrough: {
    text: 'Episodes are downloaded and served exactly as published: no transcription, ad '
      + 'detection, or cutting. The feed URL stays the same, so switching to another '
      + 'mode resumes processing for new episodes. Episodes already served untouched '
      + 'keep their original audio until you reprocess them.',
    warning: true,
  },
  direct: {
    text: 'The server lists this feed\'s episodes and processes nothing. Podcast apps play the '
      + 'publisher\'s own audio, so no ads are cut.',
    warning: true,
  },
  cue_only: {
    text: 'Cuts come only from this feed\'s ad-break start and end cue templates: no '
      + 'model call, no verification pass, and no LLM redetection. Needs one enabled '
      + 'ad-break start template and one enabled ad-break end template.',
    warning: true,
  },
};

export const PROCESSING_MODE_LABELS: Record<ProcessingMode, string> = {
  standard: 'Standard (detect and cut ads)',
  keep_content: 'Keep content only (experimental)',
  skip_detection: 'Skip ad detection (transcripts and chapters only)',
  passthrough: 'Pass-through (serve upstream audio untouched)',
  direct: 'Direct (list episodes, serve publisher audio)',
  cue_only: 'Cue-only (cut from audio cue templates, no LLM) (experimental)',
};

export const PROCESSING_MODE_ORDER: ProcessingMode[] = ['standard', 'keep_content', 'skip_detection', 'passthrough', 'direct', 'cue_only'];

// cue_only needs cue templates, which a feed only has after creation.
export const CREATE_PROCESSING_MODES = PROCESSING_MODE_ORDER.filter((m) => m !== 'cue_only');

// What the UI may offer for a feed. A direct feed is never processed, so the server
// answers 409 to every processing action; directModeAllowed comes from the server.
export function feedCapabilities(
  feed?: { processingMode?: ProcessingMode; directModeAllowed?: boolean } | null,
) {
  const direct = feed?.processingMode === 'direct';
  return {
    canProcess: !direct,
    canPickDirect: feed?.directModeAllowed === true,
    blockedReason: direct ? DIRECT_ACTION_TOOLTIP : null,
    isPassthrough: feed?.processingMode === 'passthrough',
  };
}

export const DIRECT_FEED_NOTE = 'This feed is in direct mode, so its episodes are not processed.';
export const DIRECT_ACTION_TOOLTIP = 'Not available: this feed is in direct mode.';

const KEEP_CONTENT_NONE_NOTE = 'Keep content runs as Standard while the LLM provider is set to None.';
const STANDARD_NONE_TEXT = 'Cuts ads found by text patterns, audio fingerprints and SponsorBlock marks. Cues and cross-fetch only assist.';
export const KEEP_CONTENT_DISABLED_NOTE = `Keep content only is unavailable. ${LLM_DISABLED_REASON}`;

// Hint for the selected mode; under None, keep_content and standard describe model-free detection.
export function processingModeHint(mode: ProcessingMode, llmEnabled: boolean): { text: string; warning: boolean } {
  if (llmEnabled) return PROCESSING_MODE_HINTS[mode];
  if (mode === 'keep_content') return { text: KEEP_CONTENT_NONE_NOTE, warning: false };
  if (mode === 'standard') return { text: STANDARD_NONE_TEXT, warning: false };
  return PROCESSING_MODE_HINTS[mode];
}
