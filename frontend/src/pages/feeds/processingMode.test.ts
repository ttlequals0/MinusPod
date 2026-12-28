import { describe, it, expect } from 'vitest';
import { CREATE_PROCESSING_MODES, PROCESSING_MODE_HINTS, processingModeHint } from './processingMode';

describe('processingModeHint', () => {
  it('leaves every hint alone when a provider is set', () => {
    expect(processingModeHint('standard', true)).toBe(PROCESSING_MODE_HINTS.standard);
    expect(processingModeHint('keep_content', true)).toBe(PROCESSING_MODE_HINTS.keep_content);
  });

  it('describes model-free detection for Standard under None without repeating the reason', () => {
    const hint = processingModeHint('standard', false);
    expect(hint.text).toBe(
      'Cuts ads found by text patterns, audio fingerprints and SponsorBlock marks. Cues and cross-fetch only assist.',
    );
    expect(hint.text).not.toContain('LLM provider');
  });

  it('offers detect only on new feeds and describes it without a warning', () => {
    expect(CREATE_PROCESSING_MODES).toContain('detect_only');
    expect(processingModeHint('detect_only', true).warning).toBe(false);
    expect(processingModeHint('detect_only', true).text).toContain('original audio');
  });

  it('says keep content runs as Standard under None, without a warning', () => {
    expect(processingModeHint('keep_content', false)).toEqual({
      text: 'Keep content runs as Standard while the LLM provider is set to None.',
      warning: false,
    });
  });
});
