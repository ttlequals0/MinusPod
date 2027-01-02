import { describe, it, expect } from 'vitest';
import { CREATE_PROCESSING_MODES, DIRECT_ACTION_TOOLTIP, feedCapabilities, PROCESSING_MODE_HINTS, PROCESSING_MODE_ORDER, processingModeHint } from './processingMode';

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

  it('can be picked only when the server says the feed allows it', () => {
    expect(feedCapabilities({ directModeAllowed: true }).canPickDirect).toBe(true);
    expect(feedCapabilities({ directModeAllowed: false }).canPickDirect).toBe(false);
    expect(feedCapabilities({}).canPickDirect).toBe(false);
    expect(feedCapabilities(undefined).canPickDirect).toBe(false);
  });

  it('blocks processing on a direct feed with a reason', () => {
    expect(feedCapabilities({ processingMode: 'direct' })).toMatchObject({
      canProcess: false, blockedReason: DIRECT_ACTION_TOOLTIP, isPassthrough: false,
    });
    expect(feedCapabilities({ processingMode: 'standard' })).toMatchObject({ canProcess: true, blockedReason: null });
    expect(feedCapabilities(undefined).canProcess).toBe(true);
  });

  it('reports a pass-through feed', () => {
    expect(feedCapabilities({ processingMode: 'passthrough' })).toMatchObject({ canProcess: true, isPassthrough: true });
  });

  it('explains that the server processes nothing and apps play the publisher audio', () => {
    expect(PROCESSING_MODE_HINTS.direct.text).toMatch(/processes nothing/);
    expect(PROCESSING_MODE_HINTS.direct.text).toMatch(/publisher/);
  });
});
