import { describe, it, expect, vi } from 'vitest';
import { getSetupState } from './setup';

const mocks = vi.hoisted(() => ({ apiRequest: vi.fn() }));
vi.mock('./client', () => ({ apiRequest: mocks.apiRequest }));

const valid = {
  complete: false,
  baseUrl: { value: 'http://localhost:8000', source: 'default' },
  encryptionKey: { source: 'generated', backupAcknowledged: false },
  llmConfigured: true,
};

describe('getSetupState', () => {
  it('returns a well-formed answer', async () => {
    mocks.apiRequest.mockResolvedValue(valid);
    await expect(getSetupState()).resolves.toEqual(valid);
    expect(mocks.apiRequest).toHaveBeenCalledWith('/setup/state', { retry: false });
  });

  it.each([
    ['an empty object', {}],
    ['an array', []],
    ['null', null],
    ['no nested objects', { complete: false, llmConfigured: true }],
    ['only baseUrl', { ...valid, encryptionKey: undefined }],
    ['an unknown address source', { ...valid, baseUrl: { value: 'x', source: 'other' } }],
    ['an unknown key source', { ...valid, encryptionKey: { source: 'other', backupAcknowledged: false } }],
    ['a non-boolean flag', { ...valid, complete: 'no' }],
  ])('rejects %s', async (_name, body) => {
    mocks.apiRequest.mockResolvedValue(body);
    await expect(getSetupState()).rejects.toThrow('Unexpected setup state response');
  });
});
