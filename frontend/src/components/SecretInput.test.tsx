import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import SecretInput from './SecretInput';

function expectIgnoreAttributes(input: HTMLInputElement) {
  expect(input.getAttribute('spellcheck')).toBe('false');
  expect(input.getAttribute('autocorrect')).toBe('off');
  expect(input.getAttribute('autocapitalize')).toBe('off');
  expect(input.getAttribute('data-1p-ignore')).toBe('');
  expect(input.getAttribute('data-bwignore')).toBe('true');
  expect(input.getAttribute('data-lpignore')).toBe('true');
  expect(input.getAttribute('data-form-type')).toBe('other');
  expect(input.getAttribute('data-protonpass-ignore')).toBe('true');
}

describe('SecretInput', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  describe('when -webkit-text-security is supported (Chromium/Edge/Safari)', () => {
    it('masks a text input with CSS and disables password-manager autofill', () => {
      vi.stubGlobal('CSS', { supports: vi.fn((prop: string, value: string) => prop === '-webkit-text-security' && value === 'disc') });
      render(<SecretInput aria-label="API key" className="custom-class" />);
      const input = screen.getByLabelText('API key') as HTMLInputElement;

      expect(input.type).toBe('text');
      expect(input.getAttribute('autocomplete')).toBe('off');
      expect(input.classList.contains('secret-masked')).toBe(true);
      expect(input.classList.contains('custom-class')).toBe(true);
      expectIgnoreAttributes(input);
    });

    it('removes the masking class when revealed is true', () => {
      vi.stubGlobal('CSS', { supports: vi.fn(() => true) });
      render(<SecretInput aria-label="API key" className="custom-class" revealed />);
      const input = screen.getByLabelText('API key') as HTMLInputElement;

      expect(input.type).toBe('text');
      expect(input.getAttribute('autocomplete')).toBe('off');
      expect(input.classList.contains('secret-masked')).toBe(false);
      expect(input.classList.contains('custom-class')).toBe(true);
      expectIgnoreAttributes(input);
    });
  });

  describe('when -webkit-text-security is unsupported (Firefox fallback)', () => {
    it('falls back to a password input with autocomplete=new-password', () => {
      vi.stubGlobal('CSS', { supports: vi.fn(() => false) });
      render(<SecretInput aria-label="API key" className="custom-class" />);
      const input = screen.getByLabelText('API key') as HTMLInputElement;

      expect(input.type).toBe('password');
      expect(input.getAttribute('autocomplete')).toBe('new-password');
      expect(input.classList.contains('secret-masked')).toBe(false);
      expect(input.classList.contains('custom-class')).toBe(true);
      expectIgnoreAttributes(input);
    });

    it('falls back cleanly when CSS global is absent', () => {
      vi.stubGlobal('CSS', undefined);
      render(<SecretInput aria-label="API key" />);
      const input = screen.getByLabelText('API key') as HTMLInputElement;

      expect(input.type).toBe('password');
      expect(input.getAttribute('autocomplete')).toBe('new-password');
      expect(input.classList.contains('secret-masked')).toBe(false);
      expectIgnoreAttributes(input);
    });

    it('renders plain text with autocomplete=off when revealed is true', () => {
      vi.stubGlobal('CSS', { supports: vi.fn(() => false) });
      render(<SecretInput aria-label="API key" revealed />);
      const input = screen.getByLabelText('API key') as HTMLInputElement;

      expect(input.type).toBe('text');
      expect(input.getAttribute('autocomplete')).toBe('off');
      expect(input.classList.contains('secret-masked')).toBe(false);
      expectIgnoreAttributes(input);
    });
  });
});
