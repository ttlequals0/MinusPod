import { describe, it, expect } from 'vitest';
import { accountChangeNote, cancelSlots, type SlotChoice } from './accountSwitch';

const runs = { count: 2, runs: [] };
const choice = (over: Partial<SlotChoice>): SlotChoice => ({
  slot: 'primary', changed: true, runs, action: 'cancel', ...over,
});

describe('cancelSlots', () => {
  it('names a slot whose dialog listed runs and where Cancel was chosen', () => {
    expect(cancelSlots([choice({})])).toEqual(['primary']);
  });

  it('sends nothing for the default Requeue choice', () => {
    expect(cancelSlots([choice({ action: 'requeue' })])).toEqual([]);
  });

  it('sends nothing when the preflight showed no runs, even after an earlier Cancel', () => {
    expect(cancelSlots([choice({ runs: { count: 0, runs: [] } })])).toEqual([]);
  });

  it('sends nothing while the preflight has not answered or failed', () => {
    expect(cancelSlots([choice({ runs: undefined })])).toEqual([]);
  });

  it('sends nothing for a slot whose endpoint did not change', () => {
    expect(cancelSlots([choice({ changed: false })])).toEqual([]);
  });

  it('keeps each slot on its own choice and requeues a slot whose preflight failed', () => {
    expect(cancelSlots([
      choice({ slot: 'primary' }),
      choice({ slot: 'secondary', runs: undefined }),
    ])).toEqual(['primary']);
    expect(cancelSlots([
      choice({ slot: 'primary', action: 'requeue' }),
      choice({ slot: 'secondary' }),
    ])).toEqual(['secondary']);
  });
});

describe('accountChangeNote', () => {
  const r = (action: 'cancel' | 'requeue') => ({
    runId: 'x', slug: 's', episodeId: 'e', title: 't', podcastTitle: 'p', state: 'running',
    slot: 'primary' as const, provider: null, phases: [], action,
  });

  it('says nothing when no run was stranded', () => {
    expect(accountChangeNote(undefined)).toBeNull();
    expect(accountChangeNote({ count: 0, runs: [] })).toBeNull();
  });

  it('counts cancelled and requeued jobs', () => {
    expect(accountChangeNote({ count: 3, runs: [r('cancel'), r('cancel'), r('cancel')] })).toBe('3 jobs cancelled.');
    expect(accountChangeNote({ count: 1, runs: [r('requeue')] })).toBe('1 job requeued.');
    expect(accountChangeNote({ count: 3, runs: [r('cancel'), r('requeue'), r('requeue')] }))
      .toBe('1 job cancelled, 2 jobs requeued.');
  });
});
