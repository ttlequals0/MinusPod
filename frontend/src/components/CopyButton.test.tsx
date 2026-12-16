import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import CopyButton from './CopyButton';

vi.mock('../utils/clipboard', () => ({ copyText: vi.fn().mockResolvedValue(true) }));

describe('CopyButton', () => {
  it('is a plain button, so clicking it inside a form does not submit the form', () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault());
    render(<form onSubmit={onSubmit}><CopyButton text="abc" label="Copy key" /></form>);
    const button = screen.getByRole('button', { name: 'Copy key' });
    expect(button.getAttribute('type')).toBe('button');
    fireEvent.click(button);
    expect(onSubmit).not.toHaveBeenCalled();
  });
});
