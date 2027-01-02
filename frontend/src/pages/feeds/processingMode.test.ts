import { describe, it, expect } from 'vitest';
import { CREATE_PROCESSING_MODES, directModeAllowed, PROCESSING_MODE_HINTS, PROCESSING_MODE_ORDER, processingModeHint } from './processingMode';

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

  it('says keep content runs as Standard under None, without a warning', () => {
    expect(processingModeHint('keep_content', false)).toEqual({
      text: 'Keep content runs as Standard while the LLM provider is set to None.',
      warning: false,
    });
  });
});

describe('direct mode', () => {
  it('is offered in the settings order and on create', () => {
    expect(PROCESSING_MODE_ORDER).toContain('direct');
    expect(CREATE_PROCESSING_MODES).toContain('direct');
  });

  it('is allowed only for subscribed feeds', () => {
    expect(directModeAllowed(undefined)).toBe(true);
    expect(directModeAllowed('subscribed')).toBe(true);
    for (const kind of ['local', 'recents', 'youtube']) expect(directModeAllowed(kind)).toBe(false);
  });

  it('explains that the server processes nothing and apps play the publisher audio', () => {
    expect(PROCESSING_MODE_HINTS.direct.text).toMatch(/processes nothing/);
    expect(PROCESSING_MODE_HINTS.direct.text).toMatch(/publisher/);
  });
});
