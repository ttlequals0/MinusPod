import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PatternMergeSuggestions from './PatternMergeSuggestions';

const mockSuggestions = vi.fn();
vi.mock('../api/patterns', () => ({
  getMergeSuggestions: (...a: unknown[]) => mockSuggestions(...a),
  mergePatterns: vi.fn(),
}));
const SAME_SOURCE = [{
    sponsor_id: 1, sponsor: 'Acme', suggested_keep_id: 1, pattern_ids: [1, 2],
    count: 2, result_intro_variant_count: 1, result_outro_variant_count: 0,
    members: [
      { id: 1, text_template: 'first template' },
      { id: 2, text_template: 'second template' },
    ],
  }];

describe('PatternMergeSuggestions', () => {
  beforeEach(() => mockSuggestions.mockResolvedValue(SAME_SOURCE));

  it('puts the merge button in a footer after the member list', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <PatternMergeSuggestions onMerged={() => {}} />
      </QueryClientProvider>,
    );
    const button = await screen.findByRole('button', { name: 'Merge 2 into 1' });
    const list = screen.getByRole('list');
    expect(list.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(button.parentElement?.className).toContain('sm:justify-end');
    expect(button.className).toContain('max-sm:w-full');
  });

  it('disables the merge and says why when the chosen rows mix local and community', async () => {
    mockSuggestions.mockResolvedValue([{
      ...SAME_SOURCE[0],
      members: [
        { id: 1, text_template: 'first template', source: 'local' },
        { id: 2, text_template: 'second template', source: 'community' },
      ],
    }]);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <PatternMergeSuggestions onMerged={() => {}} />
      </QueryClientProvider>,
    );
    const button = await screen.findByRole('button', { name: 'Merge 2 into 1' });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/never merged with each other/)).toBeTruthy();
    expect(button.getAttribute('aria-describedby')).toBeTruthy();
  });
});
