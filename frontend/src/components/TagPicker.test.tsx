import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import { TagPicker } from './TagPicker';

vi.mock('../api/community', () => ({
  getTagVocabulary: () => Promise.resolve({
    vocabulary_version: 1,
    all_tags: ['business', 'technology', 'universal', 'vpn'],
    podcast_genres: [{ tag: 'business', description: 'Business shows' }, { tag: 'technology', description: 'Technology shows' }],
    sponsor_industries: [{ tag: 'vpn', description: 'VPN and privacy services' }],
    special_tags: [{ tag: 'universal', description: 'Sponsors that advertise broadly' }],
  }),
}));

function renderPicker(selected: string[], onToggle = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <TagPicker selected={selected} onToggle={onToggle} ariaLabel="Tags" />
    </QueryClientProvider>,
  );
  return onToggle;
}

describe('TagPicker', () => {
  it('groups the vocabulary by category with a label per group', async () => {
    renderPicker([]);
    const genre = await screen.findByRole('group', { name: 'Podcast genre' });
    expect(within(genre).getAllByRole('button').map((b) => b.textContent)).toEqual(['business', 'technology']);
    const industry = screen.getByRole('group', { name: 'Sponsor industry' });
    expect(within(industry).getAllByRole('button').map((b) => b.textContent)).toEqual(['vpn']);
    expect(within(screen.getByRole('group', { name: 'Special' })).getByRole('button', { name: 'universal' })).toBeDefined();
  });

  it('shows each description as the chip title', async () => {
    renderPicker([]);
    expect((await screen.findByRole('button', { name: 'vpn' })).getAttribute('title')).toBe('VPN and privacy services');
  });

  it('marks selected chips pressed and toggles on click', async () => {
    const onToggle = renderPicker(['business']);
    expect((await screen.findByRole('button', { name: 'business' })).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: 'vpn' }).getAttribute('aria-pressed')).toBe('false');
    await userEvent.click(screen.getByRole('button', { name: 'vpn' }));
    expect(onToggle).toHaveBeenCalledWith('vpn');
  });

  it('toggles from the keyboard', async () => {
    const onToggle = renderPicker([]);
    (await screen.findByRole('button', { name: 'business' })).focus();
    await userEvent.keyboard('{Enter}');
    await userEvent.keyboard(' ');
    expect(onToggle).toHaveBeenCalledTimes(2);
  });

  it('keeps a tag outside the list visible and removable', async () => {
    const onToggle = renderPicker(['zzz']);
    const group = await screen.findByRole('group', { name: 'Not in the list' });
    const chip = within(group).getByRole('button', { name: 'zzz' });
    expect(chip.getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(chip);
    expect(onToggle).toHaveBeenCalledWith('zzz');
  });
});
