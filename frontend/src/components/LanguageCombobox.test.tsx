import { describe, it, expect, vi, beforeAll } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import LanguageCombobox from './LanguageCombobox';

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn();
});

function setup(value = 'en') {
  const onChange = vi.fn();
  render(
    <div>
      <button type="button">outside</button>
      <LanguageCombobox id="lang" value={value} onChange={onChange} />
    </div>,
  );
  return { onChange, input: screen.getByRole('combobox') as HTMLInputElement };
}

const optionNames = () => screen.getAllByRole('option').map((o) => o.textContent);

describe('LanguageCombobox', () => {
  it('shows the label of the current value and opens on focus', async () => {
    const { input } = setup('de');
    expect(input.value).toBe('German (de)');
    expect(screen.queryByRole('listbox')).toBeNull();
    await userEvent.click(input);
    expect(screen.getByRole('listbox')).toBeTruthy();
    expect(input.getAttribute('aria-expanded')).toBe('true');
    expect(input.value).toBe('');
  });

  it('pins English and Auto-detect first', async () => {
    const { input } = setup();
    await userEvent.click(input);
    const names = optionNames();
    expect(names[0]).toBe('Englishdefault');
    expect(names[1]).toBe('Auto-detectmultilingual');
  });

  it('filters by name or code, case-insensitively', async () => {
    const { input } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'GERM');
    expect(optionNames()).toEqual(['Germande']);
    await userEvent.clear(input);
    await userEvent.type(input, 'fr');
    expect(screen.getByRole('option', { name: /French/ })).toBeTruthy();
  });

  it('selects the highlighted option with ArrowDown and Enter', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.keyboard('{ArrowDown}{Enter}');
    expect(onChange).toHaveBeenCalledWith('auto');
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('wraps with ArrowUp from the first option to the last', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.keyboard('{ArrowUp}{Enter}');
    expect(onChange).toHaveBeenCalledWith('zh');
  });

  it('opens the list on ArrowDown when closed', async () => {
    const { input } = setup();
    input.focus();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    await userEvent.keyboard('{ArrowDown}');
    expect(screen.getByRole('listbox')).toBeTruthy();
  });

  it('jumps to the first and last options with Home and End', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.keyboard('{End}{Enter}');
    expect(onChange).toHaveBeenCalledWith('zh');
    await userEvent.click(input);
    await userEvent.keyboard('{ArrowDown}{ArrowDown}{Home}{Enter}');
    expect(onChange).toHaveBeenCalledWith('en');
  });

  it('selects an option by mouse', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.click(screen.getByRole('option', { name: /Spanish/ }));
    expect(onChange).toHaveBeenCalledWith('es');
  });

  it('closes on Escape and drops the query without changing the value', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'span{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(input.value).toBe('English (default)');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('resets the highlight to the first option when the query changes', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.keyboard('{ArrowDown}{ArrowDown}');
    await userEvent.type(input, 'ger{Enter}');
    expect(onChange).toHaveBeenCalledWith('de');
  });

  it('offers a custom code when nothing matches and a code shape is typed', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'zz');
    expect(screen.getByRole('option', { name: 'Use "zz" as a custom code' })).toBeTruthy();
    await userEvent.keyboard('{Enter}');
    expect(onChange).toHaveBeenCalledWith('zz');
  });

  it('lowercases a custom code on commit and accepts a region suffix', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'ZZ-Ab');
    await userEvent.click(screen.getByRole('option', { name: /custom code/ }));
    expect(onChange).toHaveBeenCalledWith('zz-ab');
  });

  it('shows No matches. for text that is not a code shape', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'nowhere at all{Enter}');
    expect(screen.getByText('No matches.')).toBeTruthy();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('highlights the current language on open and keeps it on Enter', async () => {
    const { input, onChange } = setup('de');
    await userEvent.click(input);
    const listbox = screen.getByRole('listbox', { name: 'Languages' });
    expect(listbox.className).toContain('z-40');
    const selected = screen.getByRole('option', { name: /German/ });
    expect(input.getAttribute('aria-activedescendant')).toBe(selected.id);
    await userEvent.keyboard('{Enter}');
    expect(onChange).toHaveBeenCalledWith('de');
  });

  it('closes on touch outside and blur outside', async () => {
    const { input } = setup('de');
    await userEvent.click(input);
    expect(screen.getByRole('listbox')).toBeTruthy();
    document.body.dispatchEvent(new TouchEvent('touchstart', { bubbles: true }));
    await screen.findByRole('combobox', { expanded: false });
    expect(screen.queryByRole('listbox')).toBeNull();

    await userEvent.click(input);
    expect(screen.getByRole('listbox')).toBeTruthy();
    await userEvent.tab();
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('closes on outside click and discards the query', async () => {
    const { input, onChange } = setup('de');
    await userEvent.click(input);
    await userEvent.type(input, 'fre');
    await userEvent.click(screen.getByRole('button', { name: 'outside' }));
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(input.value).toBe('German (de)');
    expect(onChange).not.toHaveBeenCalled();
  });
});
