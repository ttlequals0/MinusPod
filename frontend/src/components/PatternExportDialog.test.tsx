import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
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
  it('offers local and imported patterns for readiness and keeps every source downloadable', async () => {
    render(<PatternExportDialog open patterns={[
      { ...pattern, source: 'local', sponsor: 'Local sponsor' },
      { ...pattern, id: 4, source: 'imported', sponsor: 'Imported sponsor' },
      { ...pattern, id: 5, source: 'community', sponsor: 'Synced sponsor' },
    ]} onClose={() => {}} />);
    expect(screen.getByText('Imported sponsor')).toBeDefined();
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    expect(screen.getByText('Local sponsor')).toBeDefined();
    expect(screen.getByText('Imported sponsor')).toBeDefined();
    expect(screen.queryByText('Synced sponsor')).toBeNull();
    await userEvent.click(screen.getByRole('radio', { name: /Download as JSON/ }));
    expect(screen.getByText('Local sponsor')).toBeDefined();
    expect(screen.getByText('Imported sponsor')).toBeDefined();
    expect(screen.getByText('Synced sponsor')).toBeDefined();
  });

  it('lists the pattern text and sponsor as literal text', () => {
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    expectLiteralMarkup();
  });

  it('shows readiness reasons and sponsors as literal text', async () => {
    mockPreview.mockResolvedValue({
      ready: [3], ready_count: 1, warning_count: 1, rejected_count: 1, pattern_count: 1,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
      warnings: [{ id: 3, sponsor: `Acme ${MARKUP}`, warnings: [{ code: 'missing_tag', message: `Warn ${MARKUP}` }] }],
      rejected: [{ id: 4, sponsor: `Beta ${MARKUP}`, reasons: [`Reason ${MARKUP}`] }],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText(/Rejected patterns/);
    expectLiteralMarkup(document.querySelector('[role="dialog"]') ?? document.body);
  });

  it('reads the counts as one list and says why patterns were left out', async () => {
    mockPreview.mockResolvedValue({
      ready: [3, 5, 6], ready_count: 3, warning_count: 1, rejected_count: 1, pattern_count: 3,
      omitted_count: 2, omitted_reasons: { disabled: 1, unused: 1 },
      warnings: [{ id: 3, sponsor: 'Acme', warnings: [{ code: 'missing_tag', message: 'add a tag' }] }],
      rejected: [{ id: 4, sponsor: 'Beta', reasons: ['too short'] }],
    });
    render(<PatternExportDialog open patterns={[pattern]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText(/Rejected patterns/);
    const line = screen.getByText(/left out/).textContent;
    expect(line).toBe('3 ready (1 with warnings), 1 rejected, 2 left out: 1 disabled, 1 not matched recently.');
  });

  it('shows the narrowest sharing tier and the wider ones on each ready row', async () => {
    mockPreview.mockResolvedValue({
      ready: [3, 5], ready_count: 2, warning_count: 0, rejected_count: 1, pattern_count: 3,
      omitted_count: 0, omitted_reasons: { disabled: 0, unused: 0 },
      tiers: [
        { id: 3, allowed: ['show', 'ad_platform', 'network', 'all'], narrowest: 'show' },
        { id: 5, allowed: ['network'], narrowest: 'network' },
      ],
      warnings: [],
      rejected: [{ id: 4, sponsor: 'Beta', reasons: ["this show's feed is private, so the pattern cannot be shared at show level"] }],
    });
    render(<PatternExportDialog open patterns={[pattern, { ...pattern, id: 5, sponsor: 'Widgetco' }]} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('radio', { name: /Check readiness/ }));
    await userEvent.click(screen.getByRole('button', { name: 'Check readiness' }));
    await screen.findByText('Ready (2)');
    const rows = screen.getAllByRole('listitem');
    expect(rows[0].textContent).toContain('#3');
    expect(rows[0].textContent).toContain('Show');
    expect(rows[0].textContent).toContain('also Ad platform, Network, All');
    expect(rows[1].textContent).toContain('Widgetco');
    expect(rows[1].textContent).toContain('Network');
    expect(rows[1].textContent).not.toContain('also');
    expect(screen.getByText(/feed is private/)).toBeDefined();
  });
});
