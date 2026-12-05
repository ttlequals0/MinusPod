import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { SwapLabel } from './SwapLabel';

describe('SwapLabel', () => {
  it('shows the label and hides the sizer from assistive tech', () => {
    const { container } = render(<button type="button"><SwapLabel label="Protect" sizer="Unprotect" /></button>);
    expect(screen.getByRole('button', { name: 'Protect' })).toBeDefined();
    const sizer = container.querySelector('[aria-hidden="true"]') as HTMLElement;
    expect(sizer.textContent).toBe('Unprotect');
    expect(sizer.className).toContain('invisible');
  });
});
