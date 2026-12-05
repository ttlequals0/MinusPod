import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SponsorEditModal from './SponsorEditModal';
import type { Sponsor } from '../api/types';

const mockUpdateSponsor = vi.fn();

vi.mock('../api/sponsors', () => ({
  addSponsor: vi.fn(),
  updateSponsor: (...a: unknown[]) => mockUpdateSponsor(...a),
}));

const sponsor = { id: 3, name: 'Acme', aliases: [], category: null, segment_category: null, is_active: true } as unknown as Sponsor;

describe('SponsorEditModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateSponsor.mockResolvedValue({});
  });

  it('saves the edited sponsor fields', async () => {
    const onSaved = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <SponsorEditModal sponsor={sponsor} onClose={vi.fn()} onSaved={onSaved} />
      </QueryClientProvider>,
    );
    await userEvent.type(await screen.findByLabelText('Name'), ' Inc');
    expect(screen.queryByText('Tags')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await vi.waitFor(() => expect(mockUpdateSponsor).toHaveBeenCalledWith(3, expect.objectContaining({ name: 'Acme Inc' })));
    await vi.waitFor(() => expect(onSaved).toHaveBeenCalled());
  });
});
