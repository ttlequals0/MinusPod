import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SyncAddressChoice from './SyncAddressChoice';

const mockGet = vi.hoisted(() => vi.fn());
vi.mock('../../api/culvert', async (orig) => ({
  ...(await orig<typeof import('../../api/culvert')>()),
  getCulvertSettings: () => mockGet(),
}));

function renderChoice(props: Partial<React.ComponentProps<typeof SyncAddressChoice>> = {}, active = true) {
  mockGet.mockResolvedValue({ enabled: active, active, status: { state: active ? 'connected' : 'disabled', rotation: null } });
  const onChange = vi.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <SyncAddressChoice target="gPodder" value="local" onChange={onChange} warning={null} {...props} />
    </QueryClientProvider>,
  );
  return onChange;
}

beforeEach(() => vi.clearAllMocks());

describe('SyncAddressChoice', () => {
  it('offers the remote choice while Culvert is active', async () => {
    const onChange = renderChoice();
    const select = await screen.findByLabelText('Addresses to send to gPodder');
    await userEvent.selectOptions(select, 'remote');
    expect(onChange).toHaveBeenCalledWith('remote');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('is hidden while Culvert is not active and the target uses local addresses', async () => {
    renderChoice({}, false);
    await vi.waitFor(() => expect(mockGet).toHaveBeenCalled());
    expect(screen.queryByLabelText('Addresses to send to gPodder')).toBeNull();
  });

  it('keeps showing a remote target and warns when Culvert is inactive', async () => {
    renderChoice({ value: 'remote', warning: 'culvert_inactive' }, false);
    expect((await screen.findByRole('alert')).textContent).toContain('Culvert is off or has no usable address');
    const select = screen.getByLabelText('Addresses to send to gPodder') as HTMLSelectElement;
    expect(select.value).toBe('remote');
  });
  it('warns from current Culvert data and preserves remote until the user chooses local', async () => {
    const onChange = renderChoice({ value: 'remote', warning: null }, false);
    await screen.findByRole('alert');
    const select = screen.getByLabelText('Addresses to send to gPodder') as HTMLSelectElement;
    expect(select.value).toBe('remote');
    expect((screen.getByRole('option', { name: 'Remote addresses (Culvert)' }) as HTMLOptionElement).disabled).toBe(true);
    expect(onChange).not.toHaveBeenCalled();
    await userEvent.selectOptions(select, 'local');
    expect(onChange).toHaveBeenCalledWith('local');
  });

});
