import { describe, it, expect } from 'vitest';
import { reprocessMenuCopy, reprocessMenuItems } from './reprocessMenu';

describe('reprocessMenuCopy', () => {
  it('describes the YouTube pipeline for youtube feeds', () => {
    const copy = reprocessMenuCopy('youtube');
    expect(copy.reprocess.subtitle).toBe('SponsorBlock marks + patterns');
    expect(copy.full.subtitle).toBe('Marks, patterns + pass 1 LLM');
    expect(copy.redetect.subtitle).toBe('Keep transcript, add pass 1 LLM');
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

describe('pass-through reprocessing', () => {
  it.each([
    ['subscribed', true],
    ['youtube', true],
    ['subscribed', false],
  ] as const)('explains what runs for %s with llmEnabled=%s', (feedType, llmEnabled) => {
    const items = reprocessMenuItems(
      { feedType, llmEnabled, processingMode: 'passthrough', neverProcessed: false, hasOriginalAudio: true },
      ['reprocess', 'full', 'recut', 'llm'],
    );
    expect(items.map(item => item.mode)).toEqual(['reprocess', 'full', 'recut', 'llm']);
    for (const item of items.slice(0, 2)) {
      expect(item.subtitle).toContain('Pass-through');
      expect(item.tooltip).toContain('without transcription or ad detection');
    }
    expect(items[2].subtitle).toBe('Apply edits, no AI');
    expect(items[3].disabled).toBe(true);
  });

  it('keeps the process label on an unprocessed episode', () => {
    const [item] = reprocessMenuItems(
      { processingMode: 'passthrough', llmEnabled: true, neverProcessed: true },
      ['reprocess'],
    );
    expect(item.title).toBe('Process');
    expect(item.subtitle).toContain('Pass-through');
  });
});
