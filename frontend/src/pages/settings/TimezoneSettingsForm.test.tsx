import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import TimezoneSettingsForm from './TimezoneSettingsForm';

const mockGet = vi.fn();
const mockUpdate = vi.fn();

vi.mock('../../api/settings', () => ({
  getNotificationTimezone: (...args: unknown[]) => mockGet(...args),
  updateNotificationTimezone: (...args: unknown[]) => mockUpdate(...args),
}));

function renderForm() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <TimezoneSettingsForm />
    </QueryClientProvider>,
  );
}

describe('TimezoneSettingsForm', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGet.mockResolvedValue({ timezone: 'UTC' });
    mockUpdate.mockResolvedValue({ timezone: 'America/New_York' });
  });

  it('renders a searchable combobox and saves the selected timezone', async () => {
    const user = userEvent.setup();
    renderForm();
    const input = await screen.findByRole('combobox', { name: 'Timezone' }) as HTMLInputElement;
    expect(input.value).toBe('UTC');
    await user.click(input);
    await user.type(input, 'new york{Enter}');
    expect(input.value).toBe('America/New_York');
    await user.click(screen.getByRole('button', { name: 'Save timezone' }));
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledWith('America/New_York'));
  });

  it('links the error alert via aria-describedby when save fails', async () => {
    mockUpdate.mockRejectedValueOnce(new Error('Could not save timezone.'));
    const user = userEvent.setup();
    renderForm();
    const input = await screen.findByRole('combobox', { name: 'Timezone' });
    await user.click(input);
    await user.type(input, 'new york{Enter}');
    await user.click(screen.getByRole('button', { name: 'Save timezone' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Could not save timezone.');
    expect(input.getAttribute('aria-describedby')).toContain(alert.id);
  });
});
