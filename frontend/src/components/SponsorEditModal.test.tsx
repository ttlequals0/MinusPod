import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SponsorEditModal from './SponsorEditModal';
import type { Sponsor } from '../api/types';

const mockUpdateSponsor = vi.fn();
const mockUpdateTags = vi.fn();

vi.mock('../api/sponsors', () => ({
  addSponsor: vi.fn(),
  updateSponsor: (...a: unknown[]) => mockUpdateSponsor(...a),
}));
vi.mock('../api/community', () => ({
  getTagVocabulary: () => Promise.resolve({
    vocabulary_version: 1,
    all_tags: ['business', 'vpn'],
    podcast_genres: [{ tag: 'business', description: 'Business shows' }],
    sponsor_industries: [{ tag: 'vpn', description: 'VPN and privacy services' }],
    special_tags: [],
  }),
  updateSponsorTags: (...a: unknown[]) => mockUpdateTags(...a),
}));

const sponsor = { id: 3, name: 'Acme', aliases: [], category: null, segment_category: null, tags: ['business'], is_active: true } as unknown as Sponsor;

describe('SponsorEditModal tags', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUpdateSponsor.mockResolvedValue({});
    mockUpdateTags.mockResolvedValue({ sponsor_id: 3, tags: [] });
  });

  it('saves the tags toggled in the picker', async () => {
    const onSaved = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <SponsorEditModal sponsor={sponsor} onClose={vi.fn()} onSaved={onSaved} />
      </QueryClientProvider>,
    );
    expect((await screen.findByRole('button', { name: 'business' })).getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'vpn' }));
    await userEvent.click(screen.getByRole('button', { name: 'business' }));
    await userEvent.click(screen.getByRole('button', { name: /^Save/ }));
    await vi.waitFor(() => expect(mockUpdateTags).toHaveBeenCalledWith(3, ['vpn']));
  });
});
