import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import DateTimeSection from './DateTimeSection';
import { getDisplayPrefs, setDisplayPrefs } from '../../utils/displayPrefs';

const { mockGetSettings, mockUpdateSettings } = vi.hoisted(() => ({
  mockGetSettings: vi.fn(),
  mockUpdateSettings: vi.fn(),
}));
vi.mock('../../api/settings', () => ({
  getSettings: (...args: unknown[]) => mockGetSettings(...args),
  updateSettings: (...args: unknown[]) => mockUpdateSettings(...args),
}));

const optionLabels = (select: HTMLElement) => within(select).getAllByRole('option').map((o) => o.textContent);
const optionValues = (select: HTMLElement) => within(select).getAllByRole('option').map((o) => (o as HTMLOptionElement).value);

function renderSection() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><DateTimeSection /></QueryClientProvider>);
}

describe('DateTimeSection', () => {
  beforeEach(() => {
    mockGetSettings.mockReset().mockResolvedValue({ dateFormat: { value: 'auto', isDefault: true } });
    mockUpdateSettings.mockReset().mockResolvedValue({ message: 'ok' });
    setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' });
  });
  afterEach(() => setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' }));

  it('offers the three selects with example labels in the agreed order', async () => {
    renderSection();
    const date = await screen.findByLabelText('Date format');
    const time = screen.getByLabelText('Time format');
    const week = screen.getByLabelText('First day of week');
    expect(optionLabels(date)).toEqual(['Automatic (browser)', 'MM/DD/YYYY', 'DD/MM/YYYY', 'YYYY-MM-DD']);
    expect(optionValues(date)).toEqual(['auto', 'mdy', 'dmy', 'iso']);
    expect(optionLabels(time)).toEqual(['Automatic', '12-hour', '24-hour']);
    expect(optionValues(time)).toEqual(['auto', '12h', '24h']);
    expect(optionLabels(week)).toEqual(['Automatic', 'Sunday', 'Monday', 'Saturday', 'Friday']);
    expect(optionValues(week)).toEqual(['auto', 'sunday', 'monday', 'saturday', 'friday']);
  });

  it.each([
    ['Date format', 'iso', { dateFormat: 'iso' }],
    ['Time format', '24h', { timeFormat: '24h' }],
    ['First day of week', 'monday', { weekStart: 'monday' }],
  ])('saves %s on change and applies it at once', async (label, value, payload) => {
    renderSection();
    const select = await screen.findByLabelText(label);
    await waitFor(() => expect((select as HTMLSelectElement).disabled).toBe(false));
    await userEvent.selectOptions(select, value);
    await waitFor(() => expect(mockUpdateSettings).toHaveBeenCalledWith(payload));
    expect(getDisplayPrefs()).toMatchObject(payload);
    expect((select as HTMLSelectElement).value).toBe(value);
  });

  it('is titled Date and time', async () => {
    renderSection();
    expect(await screen.findByRole('heading', { name: 'Date and time' })).toBeTruthy();
  });

  it('puts the previous prefs back when the save fails', async () => {
    setDisplayPrefs({ dateFormat: 'dmy', timeFormat: '24h', weekStart: 'monday' });
    mockUpdateSettings.mockRejectedValue(new Error('save failed'));
    renderSection();
    const select = await screen.findByLabelText('Date format') as HTMLSelectElement;
    await waitFor(() => expect(select.disabled).toBe(false));
    await userEvent.selectOptions(select, 'iso');
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('save failed'));
    expect(getDisplayPrefs()).toEqual({ dateFormat: 'dmy', timeFormat: '24h', weekStart: 'monday' });
    expect(JSON.parse(localStorage.getItem('minuspod.displayPrefs') ?? '{}')).toMatchObject({ dateFormat: 'dmy' });
    expect(select.value).toBe('dmy');
  });

  it('locks the selects while a save is pending so saves cannot overlap', async () => {
    let release!: (v: unknown) => void;
    mockUpdateSettings.mockReturnValue(new Promise((resolve) => { release = resolve; }));
    renderSection();
    // A collapsed section is inert, and an inert select cannot take focus.
    await userEvent.click(screen.getByRole('button', { name: /Date and time/ }));
    const date = await screen.findByLabelText('Date format') as HTMLSelectElement;
    const time = screen.getByLabelText('Time format') as HTMLSelectElement;
    await waitFor(() => expect(date.disabled).toBe(false));
    await userEvent.selectOptions(date, 'iso');
    await waitFor(() => expect(time.disabled).toBe(true));
    expect(date.disabled).toBe(true);
    release({ message: 'ok' });
    await waitFor(() => expect(time.disabled).toBe(false));
    await waitFor(() => expect(document.activeElement).toBe(date));
    expect(mockUpdateSettings).toHaveBeenCalledTimes(1);
  });
});
