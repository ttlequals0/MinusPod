import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import SecretInput from './SecretInput';

const supported = { supports: vi.fn((prop: string, value: string) => prop === '-webkit-text-security' && value === 'disc') };
const unsupported = { supports: vi.fn(() => false) };

const cases = [
  { name: 'supported, masked', css: supported, revealed: false, type: 'text', autocomplete: 'off', masked: true },
  { name: 'supported, revealed', css: supported, revealed: true, type: 'text', autocomplete: 'off', masked: false },
  { name: 'unsupported, masked (Firefox fallback)', css: unsupported, revealed: false, type: 'password', autocomplete: 'new-password', masked: false },
  { name: 'CSS global absent', css: undefined, revealed: false, type: 'password', autocomplete: 'new-password', masked: false },
  { name: 'unsupported, revealed', css: unsupported, revealed: true, type: 'text', autocomplete: 'off', masked: false },
];

describe('SecretInput', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each(cases)('$name', ({ css, revealed, type, autocomplete, masked }) => {
    vi.stubGlobal('CSS', css);
    render(<SecretInput aria-label="API key" className="custom-class" revealed={revealed} />);
    const input = screen.getByLabelText('API key') as HTMLInputElement;

    expect(input.type).toBe(type);
    expect(input.getAttribute('autocomplete')).toBe(autocomplete);
    expect(input.classList.contains('secret-masked')).toBe(masked);
    expect(input.classList.contains('custom-class')).toBe(true);
    expect(input.getAttribute('spellcheck')).toBe('false');
    expect(input.getAttribute('autocorrect')).toBe('off');
    expect(input.getAttribute('autocapitalize')).toBe('off');
    expect(input.getAttribute('data-1p-ignore')).toBe('');
    expect(input.getAttribute('data-bwignore')).toBe('true');
    expect(input.getAttribute('data-lpignore')).toBe('true');
    expect(input.getAttribute('data-form-type')).toBe('other');
    expect(input.getAttribute('data-protonpass-ignore')).toBe('true');
  });

  it.each([
    { name: 'text', css: supported },
    { name: 'password fallback', css: unsupported },
  ])('uses a given autoComplete ($name)', ({ css }) => {
    vi.stubGlobal('CSS', css);
    render(<SecretInput aria-label="Code" autoComplete="one-time-code" />);
    expect(screen.getByLabelText('Code').getAttribute('autocomplete')).toBe('one-time-code');
  });
});
