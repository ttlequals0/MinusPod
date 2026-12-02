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
      rejected: [
        { index: 0, reasons: [`sponsor ${MARKUP} has a hostile character`] },
        { index: 3, reasons: ['sponsor is longer than 60 characters'] },
      ],
      warnings: [{ index: 1, reasons: [`note ${MARKUP}`] }],
    });
    render(<PatternImportDialog open onClose={() => {}} onComplete={() => {}} />);
    await pickFile();
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    await screen.findByRole('list', { name: 'Refused (2)' });
    expect(screen.getByText(/Row 4: sponsor is longer than 60 characters/)).toBeTruthy();
    expect(screen.getByRole('list', { name: 'Imported with a note (1)' })).toBeTruthy();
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
      'Supplement: add missing',
      'Merge: update and add',
      'Replace: keep file only',
    ]);
  });

  it('says what a replace import deletes and keeps before confirming', async () => {
    render(<PatternImportDialog open onClose={() => {}} onComplete={() => {}} />);
    await pickFile();
    await userEvent.selectOptions(screen.getByLabelText('Mode'), 'replace');
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    const confirm = await screen.findByRole('dialog', { name: 'Delete patterns that are not in the file?' });
    expect(confirm.textContent).toContain('Local patterns not in the file are deleted with their audio fingerprints, including disabled patterns if the export left them out. Synced community patterns are kept.');
    expect(confirm.textContent).toContain('A pattern whose text or sponsor was changed in the file counts as a new pattern.');
    expect(confirm.textContent).toContain('Unchanged patterns keep their fingerprints and corrections.');
    expect(screen.getByRole('button', { name: 'Delete and import' })).toBeTruthy();
  });
});

describe('PatternImportDialog result', () => {
  async function importWith(mode: string) {
    const replace = mode === 'replace';
    mockApiRequest.mockResolvedValue({
      imported: 1, updated: 2, skipped: 3, kept: replace ? 5 : 0, deleted: replace ? 4 : 0, rejected: [], warnings: [],
    });
    render(<PatternImportDialog open onClose={() => {}} onComplete={() => {}} />);
    await pickFile();
    await userEvent.selectOptions(screen.getByLabelText('Mode'), mode);
    await userEvent.click(screen.getByRole('button', { name: 'Import' }));
    if (mode === 'replace') await userEvent.click(await screen.findByRole('button', { name: 'Delete and import' }));
    return screen.findByRole('status');
  }

  it('reports kept and deleted after a replace', async () => {
    expect((await importWith('replace')).textContent).toContain('Imported 1, updated 2, skipped 3, refused 0, kept 5, deleted 4.');
  });

  it('leaves kept and deleted out of a merge result', async () => {
    expect((await importWith('merge')).textContent).not.toContain('deleted');
  });
});
