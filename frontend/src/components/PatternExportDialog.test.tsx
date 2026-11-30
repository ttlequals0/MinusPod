import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, vi } from 'vitest';
import { PatternExportDialog } from './PatternExportDialog';
import type { AdPattern } from '../api/patterns';
import { MARKUP, MARKUP_LONG, expectLiteralMarkup } from '../test/untrustedMarkup';

const mockPreview = vi.fn();

vi.mock('../api/patterns', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/patterns')>()),
  previewExportBundle: (...a: unknown[]) => mockPreview(...a),
}));

const pattern: AdPattern = {
  id: 3, scope: 'global', network_id: null, podcast_id: null, dai_platform: null,
  text_template: MARKUP_LONG, intro_variants: '[]', outro_variants: '[]', sponsor: `Acme ${MARKUP}`,
  confirmation_count: 1, false_positive_count: 0, last_matched_at: null,
  created_at: '2026-01-01T00:00:00Z', created_from_episode_id: null, is_active: true,
  can_split: false, disabled_at: null, disabled_reason: null,
};

describe('PatternExportDialog untrusted markup', () => {
  it('lists the pattern text and sponsor as literal text', () => {
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    expectLiteralMarkup();
  });

  it('shows readiness reasons and sponsors as literal text', async () => {
    mockPreview.mockResolvedValue({
      ready: [], ready_count: 0, warning_count: 1, rejected_count: 1, pattern_count: 2,
      warnings: [{ id: 3, sponsor: `Acme ${MARKUP}`, warnings: [{ code: 'w', message: `Warn ${MARKUP}` }] }],
      rejected: [{ id: 4, sponsor: `Beta ${MARKUP}`, reasons: [`Reason ${MARKUP}`] }],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText(/Rejected patterns/);
    expectLiteralMarkup(document.querySelector('[role="dialog"]') ?? document.body);
  });
});
