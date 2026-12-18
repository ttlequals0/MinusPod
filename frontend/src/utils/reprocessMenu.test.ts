import { describe, it, expect } from 'vitest';
import { fullReprocessTitle, redetectOffTooltip, reprocessMenuCopy, reprocessMenuItems } from './reprocessMenu';

describe('reprocessMenuCopy', () => {
  it('describes the YouTube pipeline for youtube feeds', () => {
    const copy = reprocessMenuCopy('youtube');
    expect(copy.reprocess.subtitle).toBe('SponsorBlock marks + patterns');
    expect(copy.full.subtitle).toBe('Marks + AI, skip patterns');
    expect(copy.redetect.subtitle).toBe('Keep transcript, add AI detection');
  });

  it('titles the full item Reprocess with AI only for youtube with the LLM on', () => {
    const full = (feedType?: string, llmEnabled = true) =>
      reprocessMenuItems({ feedType, llmEnabled, neverProcessed: false }, ['full'])[0];
    expect(full('youtube').title).toBe('Reprocess with AI');
    expect(full('youtube').subtitle).toBe('Marks + AI, skip patterns');
    expect(full('subscribed').title).toBe('Full reprocess');
    expect(full(undefined).title).toBe('Full reprocess');
    expect(full('youtube', false).title).toBe('Full reprocess');
  });

  it.each([undefined, 'subscribed', 'local'])('keeps the pattern + AI wording for %s', (feedType) => {
    const copy = reprocessMenuCopy(feedType);
    expect(copy.reprocess.subtitle).toBe('Use patterns + AI');
    expect(copy.full.subtitle).toBe('Skip patterns, AI only');
    expect(copy.redetect.subtitle).toBe('Keep transcript, re-cut');
  });

  it('describes model-free detection when the LLM provider is None', () => {
    const copy = reprocessMenuCopy(undefined, false);
    expect(copy.reprocess.subtitle).toBe('Use patterns and the other model-free detectors');
    expect(copy.full.subtitle).toBe('Same as Reprocess while the LLM provider is set to None');
    expect(copy.full.tooltip).not.toMatch(/AI/);
    expect(copy.redetect.subtitle).toBe('Keep transcript, re-cut');
  });

  it('drops the pass 1 LLM wording for youtube feeds under None', () => {
    const copy = reprocessMenuCopy('youtube', false);
    expect(JSON.stringify(copy)).not.toMatch(/pass 1 LLM/);
    expect(copy.full.subtitle).toBe('Same as Reprocess while the LLM provider is set to None');
  });
});

describe('reprocessMenuItems on a pass-through feed', () => {
  const ctx = { llmEnabled: true, neverProcessed: false, transcriptAvailable: true };
  const modes = ['reprocess', 'full', 'llm'] as const;

  it.each(modes)('keeps %s enabled', (mode) => {
    const item = reprocessMenuItems({ ...ctx, processingMode: 'passthrough' }, modes).find((i) => i.mode === mode)!;
    expect(item.disabled).toBeFalsy();
  });

  it('lifts pass-through only when the action is an explicit reprocess', () => {
    expect(redetectOffTooltip('passthrough')).toContain('pass-through');
    expect(redetectOffTooltip('passthrough', true)).toBeUndefined();
    expect(redetectOffTooltip('skip_detection', true)).toContain('skip ad detection');
  });

  it('still disables Re-detect when detection is skipped', () => {
    const item = reprocessMenuItems({ ...ctx, processingMode: 'skip_detection' }, modes).find((i) => i.mode === 'llm')!;
    expect(item.disabled).toBe(true);
  });

  it('keeps the process label on an unprocessed episode', () => {
    const [item] = reprocessMenuItems(
      { processingMode: 'passthrough', llmEnabled: true, neverProcessed: true },
      ['reprocess'],
    );
    expect(item.title).toBe('Process');
  });
});

describe('fullReprocessTitle', () => {
  it('matches the menu item title per feed type and LLM state', () => {
    expect(fullReprocessTitle('youtube', true)).toBe('Reprocess with AI');
    expect(fullReprocessTitle(undefined, true)).toBe('Full reprocess');
  });
});
