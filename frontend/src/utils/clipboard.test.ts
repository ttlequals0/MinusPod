import { afterEach, describe, expect, it, vi } from 'vitest';
import { copyText } from './clipboard';

function setEnv(clipboard: unknown, secure: boolean) {
  Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true });
  Object.defineProperty(window, 'isSecureContext', { value: secure, configurable: true });
}

describe('copyText', () => {
  afterEach(() => {
    document.body.innerHTML = '';
    delete (document as { execCommand?: unknown }).execCommand;
    setEnv(undefined, false);
  });

  it('uses navigator.clipboard in a secure context', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setEnv({ writeText }, true);
    expect(await copyText('abc')).toBe(true);
    expect(writeText).toHaveBeenCalledWith('abc');
  });

  it('uses the fallback when the context is not secure, even if clipboard exists', async () => {
    const writeText = vi.fn();
    setEnv({ writeText }, false);
    document.execCommand = vi.fn().mockReturnValue(true);
    expect(await copyText('abc')).toBe(true);
    expect(writeText).not.toHaveBeenCalled();
    expect(document.execCommand).toHaveBeenCalledWith('copy');
  });

  it('returns what execCommand returns when clipboard is undefined', async () => {
    setEnv(undefined, false);
    document.execCommand = vi.fn().mockReturnValue(false);
    expect(await copyText('abc')).toBe(false);
  });

  it('uses a readOnly input with setSelectionRange and removes it afterwards', async () => {
    setEnv(undefined, false);
    const range = vi.spyOn(HTMLInputElement.prototype, 'setSelectionRange');
    let seen: HTMLInputElement | null = null;
    document.execCommand = vi.fn(() => {
      seen = document.querySelector('input');
      return true;
    });
    await copyText('hello');
    expect(seen!.readOnly).toBe(true);
    expect(seen!.getAttribute('aria-hidden')).toBe('true');
    expect(range).toHaveBeenCalledWith(0, 5);
    expect(document.querySelector('input')).toBeNull();
    range.mockRestore();
  });

  it('removes the input when execCommand throws', async () => {
    setEnv(undefined, false);
    document.execCommand = vi.fn(() => {
      throw new Error('nope');
    });
    expect(await copyText('abc')).toBe(false);
    expect(document.querySelector('input')).toBeNull();
  });

  it('appends inside the open dialog and returns focus to the trigger', async () => {
    setEnv(undefined, false);
    document.body.innerHTML = '<div role="dialog" aria-modal="true"><button id="t">copy</button></div>';
    const trigger = document.getElementById('t') as HTMLButtonElement;
    trigger.focus();
    let parent: Element | null = null;
    document.execCommand = vi.fn(() => {
      parent = document.querySelector('input')!.parentElement;
      return true;
    });
    await copyText('abc');
    expect(parent).toBe(document.querySelector('[role="dialog"]'));
    expect(document.activeElement).toBe(trigger);
  });

  it('does not refocus body when nothing was focused', async () => {
    setEnv(undefined, false);
    document.execCommand = vi.fn().mockReturnValue(true);
    const focus = vi.spyOn(document.body, 'focus');
    await copyText('abc');
    expect(focus).not.toHaveBeenCalled();
    focus.mockRestore();
  });
});
