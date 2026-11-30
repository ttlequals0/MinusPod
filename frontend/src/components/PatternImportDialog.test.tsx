import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { PatternImportDialog } from './PatternImportDialog';
import { ApiError } from '../api/client';
import { MARKUP, expectLiteralMarkup } from '../test/untrustedMarkup';

const mockApiRequest = vi.fn();

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  apiRequest: (...a: unknown[]) => mockApiRequest(...a),
}));

async function pickFile() {
  const file = new File([JSON.stringify({ patterns: [{ text_template: 'x' }] })], 'p.json', { type: 'application/json' });
  await userEvent.upload(screen.getByLabelText('Pattern JSON file'), file);
}

describe('PatternImportDialog untrusted markup', () => {
  it('shows refused and noted row reasons as literal text', async () => {
    mockApiRequest.mockResolvedValue({
      imported: 0, updated: 0, skipped: 0,
      rejected: [{ index: 0, reasons: [`sponsor ${MARKUP} has a hostile character`] }],
      warnings: [{ index: 1, reasons: [`note ${MARKUP}`] }],
    });
    render(<PatternImportDialog open onClose={() => {}} onComplete={() => {}} />);
    await pickFile();
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    await screen.findByLabelText('Refused');
    expectLiteralMarkup();
  });

  it('shows an error message and its refused rows as literal text', async () => {
    mockApiRequest.mockRejectedValue(new ApiError(`Refused ${MARKUP}`, 400, {
      rejected: [{ index: 2, reasons: [`reason ${MARKUP}`] }],
    }));
    render(<PatternImportDialog open onClose={() => {}} onComplete={() => {}} />);
    await pickFile();
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    await screen.findByRole('alert');
    expectLiteralMarkup();
  });
});

describe('PatternImportDialog mode options', () => {
  it('labels each import mode', () => {
    render(<PatternImportDialog open onClose={() => {}} onComplete={() => {}} />);
    const options = screen.getAllByRole('option').map((o) => o.textContent);
    expect(options).toEqual([
      'Supplement: add only missing patterns',
      'Merge: update identical patterns, add the rest',
      'Replace: delete patterns not in the file, then import',
    ]);
  });
});
