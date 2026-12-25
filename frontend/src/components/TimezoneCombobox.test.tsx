import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import TimezoneCombobox from './TimezoneCombobox';
import { listTimezones } from '../utils/timezones';

const intl = Intl as unknown as { supportedValuesOf: (key: string) => string[] };
const realSupported = intl.supportedValuesOf;
const stubIntl = (fn: () => string[]) => { intl.supportedValuesOf = fn; };
afterEach(() => { intl.supportedValuesOf = realSupported; });

function setup(value = 'UTC') {
  const onChange = vi.fn();
  render(<TimezoneCombobox id="tz" value={value} onChange={onChange} />);
  return { onChange, input: screen.getByRole('combobox') };
}

describe('TimezoneCombobox', () => {
  it('shows the saved value and lists UTC first', async () => {
    const { input } = setup();
    expect((input as HTMLInputElement).value).toBe('UTC');
    await userEvent.click(input);
    expect(screen.getAllByRole('option')[0].textContent).toBe('UTC');
  });

  it('matches spaces as underscores, case-insensitively', async () => {
    const { input } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'los angeles');
    expect(screen.getByRole('option', { name: 'America/Los_Angeles' })).toBeTruthy();
  });

  it('selects with the keyboard', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'los angeles{Enter}');
    expect(onChange).toHaveBeenCalledWith('America/Los_Angeles');
  });

  it('moves with arrows, Home and End', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.keyboard('{ArrowDown}{ArrowDown}{Home}{ArrowDown}{Enter}');
    expect(onChange).toHaveBeenCalledWith(listTimezones()[1]);
  });

  it('jumps to the last option with End', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.keyboard('{End}{Enter}');
    const zones = listTimezones();
    expect(onChange).toHaveBeenCalledWith(zones[zones.length - 1]);
  });

  it('closes on Escape without changing the value', async () => {
    const { input, onChange } = setup();
    await userEvent.click(input);
    await userEvent.type(input, 'tokyo{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect((input as HTMLInputElement).value).toBe('UTC');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('announces the active option and ignores Enter after dismissal', async () => {
    const { input, onChange } = setup('Europe/Paris');
    const expectedIndex = listTimezones().indexOf('Europe/Paris') + 1;
    await userEvent.click(input);
    await userEvent.keyboard('{ArrowDown}');
    expect(input.getAttribute('aria-controls')).toBe(screen.getByRole('listbox').id);
    expect(input.getAttribute('aria-activedescendant')).toBe(screen.getAllByRole('option')[expectedIndex].id);
    await userEvent.keyboard('{Escape}{Enter}');
    expect(onChange).not.toHaveBeenCalled();
    expect(input.getAttribute('aria-activedescendant')).toBeNull();
    await userEvent.click(input);
    expect(screen.getByRole('listbox')).toBeTruthy();
  });

  it('discards free text that is not an option on outside click', async () => {
    const { input, onChange } = setup('Europe/Paris');
    await userEvent.click(input);
    await userEvent.type(input, 'nowhere');
    expect(screen.getByText('No matches.')).toBeTruthy();
    await userEvent.click(document.body);
    expect((input as HTMLInputElement).value).toBe('Europe/Paris');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('highlights the selected timezone on open and keeps it on Enter', async () => {
    const { input, onChange } = setup('Europe/Paris');
    await userEvent.click(input);
    const listbox = screen.getByRole('listbox', { name: 'Timezones' });
    expect(listbox.className).toContain('z-40');
    const selected = screen.getByRole('option', { name: 'Europe/Paris' });
    expect(selected.className).not.toContain('pointer-coarse:min-h-11');
    expect(input.getAttribute('aria-activedescendant')).toBe(selected.id);
    await userEvent.keyboard('{Enter}');
    expect(onChange).toHaveBeenCalledWith('Europe/Paris');
  });

  it('closes on touch outside and blur outside', async () => {
    const { input } = setup('UTC');
    await userEvent.click(input);
    expect(screen.getByRole('listbox')).toBeTruthy();
    document.body.dispatchEvent(new TouchEvent('touchstart', { bubbles: true }));
    expect(await screen.findByRole('combobox', { expanded: false })).toBeTruthy();
    expect(screen.queryByRole('listbox')).toBeNull();

    await userEvent.click(input);
    expect(screen.getByRole('listbox')).toBeTruthy();
    await userEvent.tab();
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('displays a saved value the browser does not list', () => {
    const { input } = setup('Mars/Olympus_Mons');
    expect((input as HTMLInputElement).value).toBe('Mars/Olympus_Mons');
  });

  it('falls back to a short list containing UTC when Intl lacks the API', () => {
    stubIntl(() => { throw new Error('unsupported'); });
    const zones = listTimezones();
    expect(zones).toContain('UTC');
    expect(zones.length).toBeLessThan(30);
  });

  it('adds UTC first when the browser list omits it', () => {
    stubIntl(() => ['Europe/Paris']);
    expect(listTimezones()).toEqual(['UTC', 'Europe/Paris']);
  });
});
