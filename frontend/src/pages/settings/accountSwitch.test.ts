import { describe, it, expect } from 'vitest';
import { accountChangeNote, cancelRunIds, type SlotChoice } from './accountSwitch';

const row = (runId: string) => ({
  runId, slug: 's', episodeId: 'e', title: 't', podcastTitle: 'p', state: 'running',
  slot: 'primary' as const, provider: null, phases: [],
});
const runs = { count: 2, runs: [row('run-1'), row('run-2')] };
const choice = (over: Partial<SlotChoice>): SlotChoice => ({
  slot: 'primary', changed: true, runs, action: 'cancel', ...over,
});

describe('cancelRunIds', () => {
  it('lists the ids of the rows a dialog showed where Cancel was chosen', () => {
    expect(cancelRunIds([choice({})])).toEqual(['run-1', 'run-2']);
  });

  it('sends nothing for the default Requeue choice', () => {
    expect(cancelRunIds([choice({ action: 'requeue' })])).toEqual([]);
  });

  it('sends nothing when the preflight showed no runs, even after an earlier Cancel', () => {
    expect(cancelRunIds([choice({ runs: { count: 0, runs: [] } })])).toEqual([]);
  });

  it('sends nothing while the preflight has not answered or failed', () => {
    expect(cancelRunIds([choice({ runs: undefined })])).toEqual([]);
  });

  it('sends nothing for a slot whose endpoint did not change', () => {
    expect(cancelRunIds([choice({ changed: false })])).toEqual([]);
  });

  it('keeps each slot on its own choice and joins a run listed in both dialogs once', () => {
    expect(cancelRunIds([
      choice({ slot: 'primary', action: 'requeue' }),
      choice({ slot: 'secondary', runs: { count: 1, runs: [row('run-2')] } }),
    ])).toEqual(['run-2']);
    expect(cancelRunIds([
      choice({ slot: 'primary' }),
      choice({ slot: 'secondary', runs: { count: 1, runs: [row('run-2')] } }),
    ])).toEqual(['run-1', 'run-2']);
  });
});

describe('accountChangeNote', () => {
  const r = (action: 'cancel' | 'requeue') => ({
    runId: 'x', slug: 's', episodeId: 'e', title: 't', podcastTitle: 'p', state: 'running',
    slot: 'primary' as const, provider: null, phases: [], action,
  });

  it('says nothing when no run was stranded', () => {
    expect(accountChangeNote(undefined)).toBeNull();
    expect(accountChangeNote({ count: 0, runs: [], cancelled: 0, requeued: 0 })).toBeNull();
  });

  it('counts cancelled and requeued jobs', () => {
    expect(accountChangeNote({ count: 3, runs: [r('cancel'), r('cancel'), r('cancel')], cancelled: 3, requeued: 0 }))
      .toBe('3 jobs cancelled.');
    expect(accountChangeNote({ count: 1, runs: [r('requeue')], cancelled: 0, requeued: 1 })).toBe('1 job requeued.');
    expect(accountChangeNote({ count: 3, runs: [r('cancel'), r('requeue'), r('requeue')], cancelled: 1, requeued: 2 }))
      .toBe('1 job cancelled, 2 jobs requeued.');
  });

  it('reports what happened when cancel was requested but every run had ended', () => {
    expect(accountChangeNote({ count: 2, runs: [r('requeue'), r('requeue')], action: 'cancel', cancelled: 0, requeued: 2 }))
      .toBe('2 jobs requeued.');
  });
});
