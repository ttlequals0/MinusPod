import { describe, it, expect } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { PatternStateCell, patternStateItems, CARD_STATE_ORDER } from './PatternStateCell';
import { STATE_PRIORITY } from './AdSieveStateBadges';

const base = { scope: 'global', network_id: null, podcast_name: null, category: 'sponsor', created_by: 'auto', trust: 'active',
  source: 'community', community_removal_reason: null, community_submit_result: null, community_variant_id: null, adsieveEditState: 'unedited' } as const;
const worst = { ...base, created_by: 'user', trust: 'unproven', community_removal_reason: 'withdrawn', adsieveEditState: 'edited', community_submit_result: 'variant' } as const;

describe('patternStateItems', () => {
  it('orders states by the fixed priority', () => {
    const items = patternStateItems({ ...worst, community_submit_result: 'rejected' }, true);
    expect(items.map((i) => i.key)).toEqual(['removed', 'rejected', 'not_used', 'edited', 'manual', 'unproven']);
    const all = patternStateItems({ ...worst, community_submit_result: 'rejected', trust: 'stale' }, true).map((i) => i.key);
    expect(all).toEqual(STATE_PRIORITY.filter((k) => all.includes(k)));
    expect(STATE_PRIORITY.indexOf('submitted')).toBeGreaterThan(STATE_PRIORITY.indexOf('edited'));
    expect(patternStateItems(worst, false).map((i) => i.key)).toEqual(['removed', 'edited', 'submitted', 'manual', 'unproven']);
  });
});

describe('patternStateItems for the mobile card', () => {
  it('lists every badge in the card order', () => {
    const items = patternStateItems({ ...worst, community_submit_result: 'rejected', trust: 'stale' }, true, CARD_STATE_ORDER);
    expect(items.map((i) => i.key)).toEqual(['manual', 'stale', 'not_used', 'removed', 'edited', 'rejected']);
    expect(items.map((i) => i.label)).toEqual(['Manual', 'Stale', 'Not used', 'Removed: withdrawn', 'Edited', 'Rejected by AdSieve']);
  });

  it('skips trust badges for a non-AdSieve pattern and Not used when matching is on', () => {
    const items = patternStateItems({ ...base, source: 'local', trust: 'stale', created_by: 'user' }, false, CARD_STATE_ORDER);
    expect(items.map((i) => i.key)).toEqual(['manual']);
  });
});

describe('Waiting for review badge', () => {
  it('shows for a queued pattern first, in the table and card order, with its help text', () => {
    const queued = { ...base, cleanup_queued: true, created_by: 'user' } as const;
    expect(patternStateItems(queued, false).map((i) => i.key)).toEqual(['queued', 'manual']);
    expect(patternStateItems(queued, false, CARD_STATE_ORDER).map((i) => i.key)).toEqual(['queued', 'manual']);
    render(<>{patternStateItems(queued, false)[0].node}</>);
    const badge = screen.getByText('Waiting for review');
    expect(badge.closest('[title]')?.getAttribute('title')).toBe('Not used for matching until Pattern Cleanup has reviewed it.');
  });

  it('is absent when the pattern is not queued', () => {
    expect(patternStateItems({ ...base, cleanup_queued: false }, false).map((i) => i.key)).not.toContain('queued');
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

  it.each(['{Enter}', ' '])('keeps focus on the same button and flips aria-expanded on %j', async (key) => {
    const user = userEvent.setup();
    render(<PatternStateCell pattern={worst} switchedOff={false} />);
    const button = screen.getByRole('button');
    button.focus();
    await user.keyboard(key);
    const expanded = screen.getByRole('button');
    expect(expanded).toBe(button);
    expect(document.activeElement).toBe(button);
    expect(button.getAttribute('aria-expanded')).toBe('true');
    await user.keyboard(key);
    expect(screen.getByRole('button')).toBe(button);
    expect(document.activeElement).toBe(button);
    expect(button.getAttribute('aria-expanded')).toBe('false');
  });
});
