/**
 * Tests for the Segment actions settings card: the per-category
 * remove/beep/keep matrix (relocated from GlobalDefaultsSection), the
 * override rows for keep/mark categories, and the global detectShowSegments
 * default added alongside them.
 */
import { useState } from 'react';
import { describe, it, expect } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SegmentActionsSection from './SegmentActionsSection';

// Mirrors the "matrix PUT payload" saved immediately per row: the harness
// builds the same partial-map shape Settings.tsx sends through
// updateSettings({ segmentCategoryActions: { [category]: action } }).
type Commit = { segmentCategoryActions: Record<string, string> } | { segmentOverrideActions: Record<string, string> };

function SegmentActionsHarness({ onCommit, initialOverrides = {} }: {
  onCommit: (payload: Commit) => void;
  initialOverrides?: Record<string, string>;
}) {
  const [actions, setActions] = useState<Record<string, string>>({});
  const [overrides, setOverrides] = useState<Record<string, string>>(initialOverrides);
  const [detectShowSegments, setDetectShowSegments] = useState(false);
  const [snipShortAsks, setSnipShortAsks] = useState(false);
  return (
    <SegmentActionsSection
      segmentCategoryActions={actions}
      onSegmentCategoryActionChange={(category, action) => {
        setActions((prev) => ({ ...prev, [category]: action }));
        onCommit({ segmentCategoryActions: { [category]: action } });
      }}
      segmentOverrideActions={overrides}
      onSegmentOverrideActionChange={(key, action) => {
        setOverrides((prev) => ({ ...prev, [key]: action }));
        onCommit({ segmentOverrideActions: { [key]: action } });
      }}
      detectShowSegments={detectShowSegments}
      onDetectShowSegmentsChange={setDetectShowSegments}
      snipShortAsks={snipShortAsks}
      onSnipShortAsksChange={setSnipShortAsks}
    />
  );
}

describe('SegmentActionsSection: category matrix', () => {
  it('describes what Mark does alongside Remove, Beep, and Keep', () => {
    render(<SegmentActionsHarness onCommit={() => {}} />);
    expect(screen.getByText(
      'Mark leaves it and adds a skippable chapter.',
      { exact: false },
    )).toBeDefined();
  });

  it('renders all seven category rows with Remove selected by default', () => {
    render(<SegmentActionsHarness onCommit={() => {}} />);
    for (const label of ['Sponsor', 'Cross-promo', 'Self-promo', 'Interaction', 'Intro', 'Outro', 'Recap']) {
      const group = screen.getByRole('radiogroup', { name: `${label} action` });
      const removeBtn = within(group).getByRole('radio', { name: 'Remove' });
      expect(removeBtn.getAttribute('aria-checked')).toBe('true');
    }
  });

  it('clicking Keep on Cross-promo commits { segmentCategoryActions: { cross_promo: "keep" } }', async () => {
    let committed: Commit | null = null;
    render(<SegmentActionsHarness onCommit={(payload) => { committed = payload; }} />);

    const group = screen.getByRole('radiogroup', { name: 'Cross-promo action' });
    await userEvent.click(within(group).getByRole('radio', { name: 'Keep' }));

    expect(committed).toEqual({ segmentCategoryActions: { cross_promo: 'keep' } });
  });

  it('clicking Beep on Intro commits { segmentCategoryActions: { intro: "beep" } } and leaves other rows untouched', async () => {
    const commits: Commit[] = [];
    render(<SegmentActionsHarness onCommit={(payload) => commits.push(payload)} />);

    const introGroup = screen.getByRole('radiogroup', { name: 'Intro action' });
    await userEvent.click(within(introGroup).getByRole('radio', { name: 'Beep' }));

    expect(commits).toEqual([{ segmentCategoryActions: { intro: 'beep' } }]);
    const sponsorGroup = screen.getByRole('radiogroup', { name: 'Sponsor action' });
    expect(within(sponsorGroup).getByRole('radio', { name: 'Remove' }).getAttribute('aria-checked')).toBe('true');
  });
});

describe('SegmentActionsSection: override rows', () => {
  it('shows both rows under Overrides with Remove selected by default', () => {
    render(<SegmentActionsHarness onCommit={() => {}} />);
    expect(screen.getByRole('heading', { name: 'Overrides' })).toBeDefined();
    expect(screen.getByText('Apply only when a segment\'s category is set to Keep or Mark.', { exact: false })).toBeDefined();
    for (const label of ['Known ad patterns', 'Inserted ads']) {
      const group = screen.getByRole('radiogroup', { name: `${label} action` });
      const radios = within(group).getAllByRole('radio');
      expect(radios.map((r) => r.getAttribute('aria-label') ?? r.textContent)).toEqual(
        ['Use category action', 'Remove', 'Beep', 'Mark', 'Keep']);
      expect(within(group).getByRole('radio', { name: 'Remove' }).getAttribute('aria-checked')).toBe('true');
    }
  });

  it('shows a stored value', () => {
    render(<SegmentActionsHarness onCommit={() => {}} initialOverrides={{ inserted_ad: 'category' }} />);
    const group = screen.getByRole('radiogroup', { name: 'Inserted ads action' });
    expect(within(group).getByRole('radio', { name: 'Use category action' }).getAttribute('aria-checked')).toBe('true');
  });

  it.each([
    ['Known ad patterns', 'Mark', { known_pattern: 'mark' }],
    ['Known ad patterns', 'Use category action', { known_pattern: 'category' }],
    ['Inserted ads', 'Beep', { inserted_ad: 'beep' }],
    ['Inserted ads', 'Keep', { inserted_ad: 'keep' }],
  ])('%s: %s commits only that row', async (label, choice, expected) => {
    const commits: Commit[] = [];
    render(<SegmentActionsHarness onCommit={(payload) => commits.push(payload)} />);
    const group = screen.getByRole('radiogroup', { name: `${label} action` });
    await userEvent.click(within(group).getByRole('radio', { name: choice }));
    expect(commits).toEqual([{ segmentOverrideActions: expected }]);
  });

  it('moves with the arrow keys like the category rows', () => {
    const commits: Commit[] = [];
    render(<SegmentActionsHarness onCommit={(payload) => commits.push(payload)} />);
    const group = screen.getByRole('radiogroup', { name: 'Known ad patterns action' });
    fireEvent.keyDown(within(group).getByRole('radio', { name: 'Remove' }), { key: 'ArrowRight' });
    expect(commits).toEqual([{ segmentOverrideActions: { known_pattern: 'beep' } }]);
  });
});

describe('SegmentActionsSection: global show-segments default', () => {
  it('renders off by default', () => {
    render(<SegmentActionsHarness onCommit={() => {}} />);
    const toggle = screen.getByRole('switch', { name: 'Detect intro, outro, and housekeeping segments' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
  });

  it('fires its own setter, not the category mutation, when switched on', async () => {
    const commits: Commit[] = [];
    render(<SegmentActionsHarness onCommit={(payload) => commits.push(payload)} />);

    const toggle = screen.getByRole('switch', { name: 'Detect intro, outro, and housekeeping segments' });
    await userEvent.click(toggle);

    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect(commits).toEqual([]);
  });
});

describe('SegmentActionsSection: global short-asks default', () => {
  const NAME = 'Detect short host asks and sponsor thanks';

  it('renders off by default', () => {
    render(<SegmentActionsHarness onCommit={() => {}} />);
    expect(screen.getByRole('switch', { name: NAME }).getAttribute('aria-checked')).toBe('false');
  });

  it('turns on without touching the category mutation or the show-segments switch', async () => {
    const commits: Commit[] = [];
    render(<SegmentActionsHarness onCommit={(payload) => commits.push(payload)} />);

    const toggle = screen.getByRole('switch', { name: NAME });
    await userEvent.click(toggle);

    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect(commits).toEqual([]);
    expect(screen.getByRole('switch', { name: 'Detect intro, outro, and housekeeping segments' })
      .getAttribute('aria-checked')).toBe('false');
  });
});
