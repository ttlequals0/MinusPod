/**
 * SegmentActionToggle only wires the fixed remove/beep/keep action set onto
 * SegmentedToggle; the keyboard contract is tested in SegmentedToggle.test.tsx.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SegmentActionToggle from './SegmentActionToggle';
import { SEGMENT_ACTIONS, SEGMENT_ACTION_LABELS } from '../utils/segmentCategory';

describe('SegmentActionToggle', () => {
  it('renders every segment action, in order, as one named radiogroup', () => {
    render(
      <SegmentActionToggle value="beep" onChange={vi.fn()} ariaLabel="Sponsor action" />,
    );
    const group = screen.getByRole('radiogroup', { name: 'Sponsor action' });
    expect(within(group).getAllByRole('radio').map((el) => el.textContent))
      .toEqual(SEGMENT_ACTIONS.map((action) => SEGMENT_ACTION_LABELS[action]));
    expect(screen.getByRole('radio', { name: 'Beep' }).getAttribute('aria-checked')).toBe('true');
  });

  it('reports the clicked action', async () => {
    const onChange = vi.fn();
    render(
      <SegmentActionToggle value="remove" onChange={onChange} ariaLabel="Sponsor action" />,
    );
    await userEvent.setup().click(screen.getByRole('radio', { name: 'Keep' }));
    expect(onChange).toHaveBeenCalledWith('keep');
  });

  describe('with an inherit option', () => {
    const inherit = { label: 'Inherit', ariaLabel: 'Inherit global (Remove)' };

    it('renders Inherit first, followed by the four actions', () => {
      render(
        <SegmentActionToggle value="inherit" onChange={vi.fn()} ariaLabel="Sponsor action" inherit={inherit} />,
      );
      const radios = within(screen.getByRole('radiogroup', { name: 'Sponsor action' })).getAllByRole('radio');
      expect(radios).toHaveLength(5);
      expect(radios.map((el) => el.textContent)).toEqual(['Inherit', 'Remove', 'Beep', 'Keep', 'Mark']);
      expect(radios[0].getAttribute('aria-label')).toBe('Inherit global (Remove)');
    });

    it('checks Inherit with the normal selected style when the value is inherit', () => {
      render(
        <SegmentActionToggle value="inherit" onChange={vi.fn()} ariaLabel="Sponsor action" inherit={inherit} />,
      );
      const radio = screen.getByRole('radio', { name: 'Inherit global (Remove)' });
      expect(radio.getAttribute('aria-checked')).toBe('true');
      expect(radio.className).toContain('bg-primary/10');
      expect(screen.getByRole('radio', { name: 'Remove' }).getAttribute('aria-checked')).toBe('false');
    });

    it('reports inherit when Inherit is clicked', async () => {
      const onChange = vi.fn();
      render(
        <SegmentActionToggle value="keep" onChange={onChange} ariaLabel="Sponsor action" inherit={inherit} />,
      );
      await userEvent.setup().click(screen.getByRole('radio', { name: 'Inherit global (Remove)' }));
      expect(onChange).toHaveBeenCalledWith('inherit');
    });
  });

  it('fills the row on phones only for the five-choice per-feed selector', () => {
    const { rerender } = render(
      <SegmentActionToggle value="inherit" onChange={vi.fn()} ariaLabel="Sponsor action" inherit={{ label: 'Inherit', ariaLabel: 'Inherit global (Remove)' }} />,
    );
    expect(screen.getAllByRole('radio').every((r) => r.className.includes('max-sm:flex-auto'))).toBe(true);
    rerender(<SegmentActionToggle value="remove" onChange={vi.fn()} ariaLabel="Sponsor action" />);
    expect(screen.getAllByRole('radio').some((r) => r.className.includes('max-sm:flex-auto'))).toBe(false);
  });

  // The fourth label (Mark) must render in full, never truncated, at 390px.
  // No width assertion is available in jsdom, so this pins the contract at
  // the class level instead: four full-text options, none truncating.
  it('renders all four options full-text, with no truncating class', () => {
    render(
      <SegmentActionToggle value="remove" onChange={vi.fn()} ariaLabel="Sponsor action" />,
    );
    const radios = screen.getAllByRole('radio');
    expect(radios).toHaveLength(4);
    expect(radios.map((r) => r.textContent)).toEqual(['Remove', 'Beep', 'Keep', 'Mark']);
    for (const radio of radios) {
      expect(radio.className).not.toMatch(/truncate|text-ellipsis|overflow-hidden/);
    }
  });
});
