import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { PatternStateCell, patternStateItems, STATE_PRIORITY } from './PatternStateCell';

const base = { scope: 'global', network_id: null, podcast_name: null, category: 'sponsor', created_by: 'auto', trust: 'active',
  source: 'community', community_removal_reason: null, community_submit_result: null, community_variant_id: null, adsieveEditState: 'unedited' } as const;
const worst = { ...base, created_by: 'user', trust: 'unproven', community_removal_reason: 'withdrawn', adsieveEditState: 'edited', community_submit_result: 'variant' } as const;

describe('patternStateItems', () => {
  it('orders states by the fixed priority', () => {
    const items = patternStateItems({ ...worst, community_submit_result: 'rejected' }, true);
    expect(items.map((i) => i.key)).toEqual(['removed', 'rejected', 'not_used', 'edited', 'manual', 'unproven']);
    expect(STATE_PRIORITY.indexOf('submitted')).toBeGreaterThan(STATE_PRIORITY.indexOf('edited'));
    expect(patternStateItems(worst, false).map((i) => i.key)).toEqual(['removed', 'edited', 'submitted', 'manual', 'unproven']);
  });
});

describe('PatternStateCell', () => {
  it('renders no state badge or control when there is none', () => {
    render(<PatternStateCell pattern={base} switchedOff={false} />);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('shows one state badge and no control for a single state', () => {
    render(<PatternStateCell pattern={{ ...base, created_by: 'user' }} switchedOff={false} />);
    expect(screen.getByText('Manual')).toBeDefined();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('collapses to the top state with a +N control that lists the hidden states and expands', () => {
    render(<PatternStateCell pattern={worst} switchedOff={false} />);
    expect(screen.getByText('Removed: withdrawn')).toBeDefined();
    expect(screen.queryByText('Edited')).toBeNull();
    const toggle = screen.getByRole('button', { name: '4 more: Edited, Submitted as a variant, Manual, Unproven' });
    expect(toggle.textContent).toBe('+4');
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.getAttribute('title')).toBe('4 more: Edited, Submitted as a variant, Manual, Unproven');
    fireEvent.click(toggle);
    for (const text of ['Removed: withdrawn', 'Edited', 'Submitted as a variant', 'Manual', 'Unproven']) expect(screen.getByText(text)).toBeDefined();
    const less = screen.getByRole('button', { name: 'Show less' });
    expect(less.textContent).toBe('Show less');
    expect(less.getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(less);
    expect(screen.queryByText('Edited')).toBeNull();
    expect(screen.getByRole('button').getAttribute('aria-expanded')).toBe('false');
  });

  it('does not bubble the toggle click to the row', () => {
    let rowClicks = 0;
    render(<div onClick={() => { rowClicks += 1; }}><PatternStateCell pattern={worst} switchedOff={false} /></div>);
    fireEvent.click(screen.getByRole('button'));
    expect(rowClicks).toBe(0);
  });
});
