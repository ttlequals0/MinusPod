/** useDetectionCorrections: a confirm can upvote an AdSieve pattern, so the pattern lists refresh. */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useDetectionCorrections } from './useDetectionCorrections';
import type { ReviewDetection } from '../../api/detections';

const mockSubmit = vi.fn();

vi.mock('../../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/patterns')>()),
  submitCorrection: (...a: unknown[]) => mockSubmit(...a),
}));

const detection = { feedSlug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', start: 10, end: 40 } as ReviewDetection;

beforeEach(() => {
  vi.clearAllMocks();
  mockSubmit.mockResolvedValue({});
});

describe('useDetectionCorrections', () => {
  it('refreshes the pattern lists and counts after a confirm', async () => {
    const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
    const spy = vi.spyOn(client, 'invalidateQueries');
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useDetectionCorrections({ stopAudition: vi.fn() }), { wrapper });
    result.current.approve(detection);
    await waitFor(() => {
      const keys = spy.mock.calls.map((c) => (c[0] as { queryKey?: unknown[] })?.queryKey?.[0]);
      expect(keys).toContain('patterns');
      expect(keys).toContain('patternStats');
    });
  });
});
