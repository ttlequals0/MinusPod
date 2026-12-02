import { fireEvent, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PatternMergeSuggestions from './PatternMergeSuggestions';

const mockSuggestions = vi.fn();
const mockMerge = vi.fn();
vi.mock('../api/patterns', () => ({
  getMergeSuggestions: (...a: unknown[]) => mockSuggestions(...a),
  mergePatterns: (...a: unknown[]) => mockMerge(...a),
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

  it('shows the server message when a merge is refused', async () => {
    mockMerge.mockRejectedValue(new Error('Your own patterns and AdSieve patterns are never merged with each other.'));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <PatternMergeSuggestions onMerged={() => {}} />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Merge 2 into 1' }));
    expect(await screen.findByText(/never merged with each other/)).toBeTruthy();
  });
});
