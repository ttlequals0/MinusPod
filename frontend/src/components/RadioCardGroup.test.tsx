import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import RadioCardGroup from './RadioCardGroup';
import { Badge } from './Badge';

describe('RadioCardGroup', () => {
  it('dims only the radio and label/help when blocked, keeping the warning note at full opacity', () => {
    render(
      <RadioCardGroup
        name="choice"
        ariaLabel="Choices"
        value="a"
        onChange={vi.fn()}
        options={[
          { value: 'a', label: 'Option A', help: 'Active option' },
          {
            value: 'b',
            label: 'Option B',
            badge: <Badge tone="primary">Beta</Badge>,
            help: 'Blocked option',
            blocked: true,
            note: 'Warning stays crisp.',
          },
        ]}
      />,
    );

    expect(screen.getByText('Beta')).toBeDefined();
    const note = screen.getByText('Warning stays crisp.');
    expect(note.className).not.toContain('opacity-60');
    expect(note.closest('.opacity-60')).toBeNull();
    const described = document.querySelector('input[aria-describedby]') as HTMLInputElement;
    expect(document.getElementById(described.getAttribute('aria-describedby')!)?.textContent).toBe('Warning stays crisp.');
    const help = screen.getByText('Blocked option');
    expect(help.closest('.opacity-60')).not.toBeNull();
  });

  it('keeps interactive controls inside note clickable when the option is blocked', async () => {
    const onRetry = vi.fn();
    render(
      <RadioCardGroup
        name="choice"
        ariaLabel="Choices"
        value="a"
        onChange={vi.fn()}
        options={[
          { value: 'a', label: 'Option A', help: 'Active option' },
          {
            value: 'b',
            label: 'Option B',
            help: 'Blocked option',
            blocked: true,
            note: <button type="button" onClick={onRetry}>Retry</button>,
          },
        ]}
      />,
    );

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
