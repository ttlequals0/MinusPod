import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import FailoverSection from './FailoverSection';
import type { FailoverOverview } from '../../api/failover';
import type { ClaudeModel } from '../../api/types';
import { makeFailoverProbe, makeFailoverTarget } from '../../test/failover';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { llmState } from '../../test/llmEnabled';
import { ALL_BACKENDS_AVAILABLE } from './WhisperBackendOptions';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

type Props = Parameters<typeof FailoverSection>[0];

const models: ClaudeModel[] = [{ id: 'gpt-5', name: 'GPT-5' }];

const unprobed = makeFailoverProbe();
const idle = makeFailoverTarget();
const unconfigured = makeFailoverTarget({ configured: false });

function makeOverview(overrides: Partial<FailoverOverview> = {}): FailoverOverview {
  return {
    targets: {
      'llm-a': idle, 'llm-b': idle, transcriber: idle,
    },
    probes: {
      'llm-a': unprobed, 'llm-b': unprobed, 'llm-failover': unprobed,
      transcriber: unprobed, 'transcriber-failover': unprobed,
    },
    policy: { probeIntervalMinutes: 5, recoveryProbes: 3 },
    events: [],
    ...overrides,
  };
}

const baseLlm: Props['llm'] = {
  enabled: false, provider: '', baseUrl: '', timeoutSeconds: null, maxRetries: null,
  detectionModel: '', reviewModel: '', verificationModel: '', chaptersModel: '',
  apiKeyConfigured: false, headerNames: [],
};

const baseWhisper: Props['whisper'] = {
  enabled: false, backend: 'openai-api', model: '', apiBaseUrl: '', apiModel: 'whisper-1',
  apiTimeoutSeconds: 600, maxAttempts: null, language: '', apiKeyConfigured: false, headerNames: [],
};

function props(overrides: Partial<Props> = {}): Props {
  return {
    overview: makeOverview(),
    overviewLoading: false,
    onTrigger: vi.fn(),
    onCancel: vi.fn(),
    onProbeNow: vi.fn(),
    actionPending: false,
    probePending: false,
    actionError: null,
    probeIntervalMinutes: 5,
    onProbeIntervalChange: vi.fn(),
    recoveryProbes: 3,
    onRecoveryProbesChange: vi.fn(),
    llm: baseLlm,
    onLlmChange: vi.fn(),
    onLlmApiKeySave: vi.fn().mockResolvedValue(undefined),
    onLlmApiKeyClear: vi.fn().mockResolvedValue(undefined),
    onLlmHeadersChange: vi.fn().mockResolvedValue(undefined),
    failoverCatalog: { models, isLoading: false, isError: false },
    whisper: baseWhisper,
    activeWhisperMaxAttempts: 2,
    onWhisperChange: vi.fn(),
    onWhisperApiKeySave: vi.fn().mockResolvedValue(undefined),
    onWhisperApiKeyClear: vi.fn().mockResolvedValue(undefined),
    onWhisperHeadersChange: vi.fn().mockResolvedValue(undefined),
    skipFlacCompression: false,
    cryptoReady: true,
    ...overrides,
  };
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

function sectionWith(overrides: Partial<Props> = {}) {
  return (
    <QueryClientProvider client={qc}>
      <FailoverSection {...props(overrides)} />
    </QueryClientProvider>
  );
}

function renderSection(overrides: Partial<Props> = {}) {
  return render(sectionWith(overrides));
}

async function openSection() {
  const header = screen.getByRole('button', { name: /^Failover/ });
  if (header.getAttribute('aria-expanded') !== 'true') await userEvent.click(header);
}

beforeEach(() => {
  localStorage.clear();
});

describe('FailoverSection status rows', () => {
  it('shows one status row per target with trigger or cancel', async () => {
    const onTrigger = vi.fn(); const onCancel = vi.fn();
    renderSection({ onTrigger, onCancel, overview: makeOverview({
      targets: {
        'llm-a': makeFailoverTarget({ active: true, source: 'probe', since: '2026-10-05T00:00:00Z', reason: 'HTTP 503' }),
        'llm-b': idle, transcriber: unconfigured } }) });
    await openSection();
    expect(screen.getByText('Provider A')).toBeDefined();
    expect(screen.getByText('Failed over')).toBeDefined();
    expect(screen.getByText(/HTTP 503/)).toBeDefined();
    await userEvent.click(screen.getByRole('button', { name: 'Cancel failover for Provider A' }));
    expect(onCancel).toHaveBeenCalledWith('llm-a');
    await userEvent.click(screen.getByRole('button', { name: 'Trigger failover for Provider B' }));
    expect(onTrigger).toHaveBeenCalledWith('llm-b');
    expect((screen.getByRole('button', { name: 'Trigger failover for Transcriber' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText('Failover not configured')).toBeDefined();
  });

  it('shows a disabled Provider B as off with no action', async () => {
    renderSection({ overview: makeOverview({
      targets: { 'llm-a': idle, 'llm-b': makeFailoverTarget({ enabled: false }), transcriber: idle } }) });
    await openSection();
    expect(screen.getByText('Provider B is off')).toBeDefined();
    expect(screen.getByText('Off')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Trigger failover for Provider B' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Trigger failover for Provider A' })).toBeDefined();
  });

  it('badges a probed target by reachability', async () => {
    renderSection({ overview: makeOverview({
      probes: {
        'llm-a': makeFailoverProbe({ reachable: true, checkedAt: '2026-10-05T00:00:00Z' }),
        'llm-b': makeFailoverProbe({ reachable: false, checkedAt: '2026-10-05T00:00:00Z' }),
        'llm-failover': unprobed, transcriber: unprobed, 'transcriber-failover': unprobed,
      } }) });
    await openSection();
    expect(screen.getByText('Healthy')).toBeDefined();
    expect(screen.getByText('Unreachable')).toBeDefined();
    // Transcriber plus the two standby rows are unprobed.
    expect(screen.getAllByText('Unprobed')).toHaveLength(3);
  });

  it('shows the standby accounts as rows without actions', async () => {
    renderSection({ overview: makeOverview({
      targets: { 'llm-a': idle, 'llm-b': idle, transcriber: unconfigured },
      probes: {
        'llm-a': unprobed, 'llm-b': unprobed, transcriber: unprobed,
        'llm-failover': makeFailoverProbe({ reachable: false, detail: 'Connection refused', checkedAt: '2026-10-05T00:00:00Z' }),
        'transcriber-failover': unprobed,
      } }) });
    await openSection();
    const rows = within(screen.getByRole('list', { name: 'Failover status' })).getAllByRole('listitem');
    expect(rows.map((r) => r.querySelector('span')?.textContent)).toEqual(
      ['Provider A', 'Provider B', 'Transcriber', 'LLM failover', 'Transcriber failover']);
    const [llmStandby, whisperStandby] = rows.slice(3);
    expect(within(llmStandby).getByText('Unreachable')).toBeDefined();
    expect(within(llmStandby).getByText(/Connection refused/)).toBeDefined();
    expect(within(whisperStandby).getByText('Not configured')).toBeDefined();
    expect(within(llmStandby).queryByRole('button')).toBeNull();
    expect(within(whisperStandby).queryByRole('button')).toBeNull();
  });

  it('probe now calls back', async () => {
    const onProbeNow = vi.fn();
    renderSection({ onProbeNow });
    await openSection();
    await userEvent.click(screen.getByRole('button', { name: 'Probe now' }));
    expect(onProbeNow).toHaveBeenCalled();
  });

  it('lists recent events', async () => {
    renderSection({ overview: makeOverview({ events: [
      { id: 1, target: 'llm-a', action: 'trigger', source: 'auto', reason: 'Connection refused', createdAt: '2026-10-05T00:00:00Z' },
    ] }) });
    await openSection();
    expect(screen.getByText('Recent events (1)')).toBeDefined();
    expect(screen.getByText(/Connection refused/)).toBeDefined();
  });
});

describe('FailoverSection LLM failover', () => {
  it('hides llm failover fields until enabled and shows four model pickers when on', async () => {
    const { rerender } = renderSection({ llm: { ...baseLlm, enabled: false } });
    await openSection();
    expect(screen.queryByLabelText('Failover provider type')).toBeNull();
    rerender(sectionWith({ llm: { ...baseLlm, enabled: true, provider: 'openai-compatible' } }));
    expect(screen.getByLabelText('Failover provider type')).toBeDefined();
    for (const label of ['Detection model', 'Review model', 'Verification model', 'Chapters model']) {
      expect(screen.getByLabelText(label)).toBeDefined();
    }
    expect(screen.getAllByText('Same as detection').length).toBeGreaterThan(0);
  });

  it('shows the base URL only for configurable provider types', async () => {
    const { rerender } = renderSection({ llm: { ...baseLlm, enabled: true, provider: 'anthropic' } });
    await openSection();
    expect(screen.queryByLabelText('Failover base URL')).toBeNull();
    rerender(sectionWith({ llm: { ...baseLlm, enabled: true, provider: 'ollama' } }));
    expect(screen.getByLabelText('Failover base URL')).toBeDefined();
  });

  it('clears the base URL and models when the provider type changes', async () => {
    const onLlmChange = vi.fn();
    renderSection({ onLlmChange, llm: { ...baseLlm, enabled: true, provider: 'ollama', baseUrl: 'http://example.com/v1', detectionModel: 'gpt-5' } });
    await openSection();
    await userEvent.selectOptions(screen.getByLabelText('Failover provider type'), 'anthropic');
    expect(onLlmChange).toHaveBeenCalledWith({
      provider: 'anthropic', baseUrl: '',
      detectionModel: '', reviewModel: '', verificationModel: '', chaptersModel: '',
    });
  });

  it('clears failover models when the base URL changes', async () => {
    const onLlmChange = vi.fn();
    renderSection({ onLlmChange, llm: {
      ...baseLlm, enabled: true, provider: 'ollama', baseUrl: 'http://old.example/v1',
      detectionModel: 'old-detection', verificationModel: 'old-verification',
    } });
    await openSection();

    fireEvent.change(screen.getByLabelText('Failover base URL'), {
      target: { value: 'http://new.example/v1' },
    });

    expect(onLlmChange).toHaveBeenCalledWith({
      baseUrl: 'http://new.example/v1',
      detectionModel: '', reviewModel: '', verificationModel: '', chaptersModel: '',
    });
  });

  it('sends blank timeout and retries as null', async () => {
    const onLlmChange = vi.fn();
    renderSection({ onLlmChange, llm: { ...baseLlm, enabled: true, provider: 'anthropic', timeoutSeconds: 90 } });
    await openSection();
    await userEvent.clear(screen.getByLabelText('Failover request timeout (seconds)'));
    expect(onLlmChange).toHaveBeenLastCalledWith({ timeoutSeconds: null });
    expect((screen.getByLabelText('Failover max retries') as HTMLInputElement).placeholder).toBe('3');
  });
});

describe('FailoverSection transcription failover', () => {
  it('transcriber failover switches fields by backend', async () => {
    renderSection({ whisper: { ...baseWhisper, enabled: true, backend: 'local' } });
    await openSection();
    expect(screen.getByLabelText('Local model')).toBeDefined();
    expect(screen.queryByLabelText('API base URL')).toBeNull();
  });

  it('offers parakeet and hides model and API fields for it', async () => {
    renderSection({ whisper: { ...baseWhisper, enabled: true, backend: 'parakeet' } });
    await openSection();
    const select = screen.getByLabelText('Failover backend') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['local', 'parakeet', 'mlx-whisper', 'openai-api']);
    expect(screen.queryByLabelText('Local model')).toBeNull();
    expect(screen.queryByLabelText('API base URL')).toBeNull();
    expect(screen.getByText('Runs on this server; no model or endpoint settings.')).toBeDefined();
  });

  it('offers a model field for the mlx-whisper failover backend', async () => {
    renderSection({ whisper: { ...baseWhisper, enabled: true, backend: 'mlx-whisper' } });
    await openSection();
    expect(screen.getByLabelText('Local model')).toBeDefined();
    expect(screen.getByText('MLX Whisper model name: tiny, base, small, medium, large-v3 or large-v3-turbo.')).toBeDefined();
    expect(screen.queryByLabelText('API base URL')).toBeNull();
  });

  it('disables the mlx-whisper failover backend when it is not installed', async () => {
    renderSection({ whisper: { ...baseWhisper, enabled: true, backend: 'local' }, availability: { ...ALL_BACKENDS_AVAILABLE, mlx: false } });
    await openSection();
    const option = screen.getByRole('option', { name: /MLX Whisper/ }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
    expect(option.textContent).toContain('not installed');
    expect(screen.getByText(/does not include MLX Whisper \(Apple silicon Macs only\), so it cannot be selected/)).toBeDefined();
  });

  it('disables a failover backend that is not installed and says why', async () => {
    renderSection({ whisper: { ...baseWhisper, enabled: true, backend: 'parakeet' }, availability: { ...ALL_BACKENDS_AVAILABLE, local: false } });
    await openSection();
    const local = screen.getByRole('option', { name: /faster-whisper/ }) as HTMLOptionElement;
    expect(local.disabled).toBe(true);
    expect(local.textContent).toContain('not installed');
    expect((screen.getByRole('option', { name: /Parakeet/ }) as HTMLOptionElement).disabled).toBe(false);
    expect(screen.getByText(/does not include faster-whisper, so it cannot be selected/)).toBeDefined();
  });

  it('leaves only the remote failover API selectable when no local backend is installed', async () => {
    renderSection({
      whisper: { ...baseWhisper, enabled: true }, availability: { local: false, parakeet: false, mlx: false },
    });
    await openSection();
    expect(screen.getByText(/no local transcription packages/)).toBeDefined();
    expect((screen.getByRole('option', { name: /Remote API/ }) as HTMLOptionElement).disabled).toBe(false);
  });

  it('shows the API fields for the API backend', async () => {
    renderSection({ whisper: { ...baseWhisper, enabled: true, backend: 'openai-api' } });
    await openSection();
    expect(screen.getByLabelText('API base URL')).toBeDefined();
    expect(screen.getByLabelText('API model')).toBeDefined();
    expect(screen.getByLabelText('API timeout (seconds)')).toBeDefined();
    expect(screen.getByLabelText('Max upload attempts')).toBeDefined();
    expect(screen.queryByLabelText('Local model')).toBeNull();
    expect(screen.getByLabelText('Language')).toBeDefined();
  });

  it('does not run a connection test when the standby API key is saved', async () => {
    const onWhisperApiKeySave = vi.fn().mockResolvedValue(undefined);
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    renderSection({ onWhisperApiKeySave, whisper: { ...baseWhisper, enabled: true, backend: 'openai-api', apiBaseUrl: 'https://example.com/v1' } });
    await openSection();
    await userEvent.type(screen.getByLabelText('API key'), 'sk-example');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Key saved.')).toBeDefined();
    expect(onWhisperApiKeySave).toHaveBeenCalledWith('sk-example');
    expect(fetchSpy.mock.calls.some(([url]) => String(url).includes('/test'))).toBe(false);
    fetchSpy.mockRestore();
  });

  it('edits standby attempts and clearing restores dynamic inheritance', async () => {
    const onWhisperChange = vi.fn();
    const { rerender } = renderSection({
      onWhisperChange, activeWhisperMaxAttempts: 3,
      whisper: { ...baseWhisper, enabled: true, maxAttempts: 5 },
    });
    await openSection();
    const field = screen.getByLabelText('Max upload attempts') as HTMLInputElement;
    expect(field.value).toBe('5');
    await userEvent.clear(field);
    expect(onWhisperChange).toHaveBeenLastCalledWith({ maxAttempts: null });
    await userEvent.type(field, '4');
    expect(onWhisperChange).toHaveBeenLastCalledWith({ maxAttempts: 4 });
    field.blur();
    rerender(sectionWith({
      activeWhisperMaxAttempts: 7,
      whisper: { ...baseWhisper, enabled: true, maxAttempts: null },
    }));
    expect(field.value).toBe('');
    expect(field.placeholder).toBe('7');
  });
});

describe('FailoverSection: LLM provider None', () => {
  const offOverview = makeOverview({
    probes: {
      'llm-a': makeFailoverProbe({ detail: 'LLM disabled' }), 'llm-b': makeFailoverProbe({ detail: 'LLM disabled' }),
      'llm-failover': makeFailoverProbe({ detail: 'LLM disabled' }),
      transcriber: makeFailoverProbe({ reachable: true, checkedAt: '2026-10-05T00:00:00Z' }),
      'transcriber-failover': unprobed,
    },
  });

  it('reads the LLM rows as disabled, not unprobed or failed, and offers no LLM failover action', async () => {
    llmState.enabled = false;
    renderSection({ overview: offOverview });
    await openSection();
    expect(screen.getAllByText('LLM disabled')).toHaveLength(3);
    expect(screen.getAllByText('Unprobed')).toHaveLength(1);
    expect(screen.queryByRole('button', { name: 'Trigger failover for Provider A' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Trigger failover for Provider B' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Trigger failover for Transcriber' })).toBeDefined();
  });

  it('states the reason once as a hidden description per row, with one visible failover note above the LLM block', async () => {
    llmState.enabled = false;
    renderSection({ overview: offOverview });
    await openSection();
    expect(screen.getAllByText('LLM provider is set to None.').every((el) => el.className.includes('sr-only'))).toBe(true);
    expect(screen.getAllByText('LLM provider is set to None.')).toHaveLength(3);
    const note = screen.getByText('LLM failover is unavailable. LLM provider is set to None.');
    const llmBlock = screen.getByRole('switch', { name: 'Enable LLM failover' }).closest('fieldset')!;
    expect(llmBlock.contains(note)).toBe(true);
    expect(llmBlock.contains(screen.getByRole('switch', { name: 'Enable transcription failover' }))).toBe(false);
    const row = screen.getByText('Provider A').closest('li')!;
    expect(document.getElementById(row.getAttribute('aria-describedby')!)?.textContent).toBe('LLM provider is set to None.');
  });

  it('disables the LLM failover settings with the reason and keeps transcription failover usable', async () => {
    llmState.enabled = false;
    renderSection({ overview: offOverview });
    await openSection();
    expectGatedByLlm(screen.getByRole('switch', { name: 'Enable LLM failover' }));
    expectNotGatedByLlm(screen.getByRole('switch', { name: 'Enable transcription failover' }));
    expectNotGatedByLlm(screen.getByLabelText('Probe interval (minutes)'));
  });

  it('shows the normal rows when the provider is set', async () => {
    renderSection();
    await openSection();
    expect(screen.queryByText('LLM disabled')).toBeNull();
    expect(screen.getByRole('button', { name: 'Trigger failover for Provider A' })).toBeDefined();
    expectNotGatedByLlm(screen.getByRole('switch', { name: 'Enable LLM failover' }));
  });
});

describe('FailoverSection: failover provider select', () => {
  it('never offers None', async () => {
    renderSection({ llm: { ...baseLlm, enabled: true, provider: 'anthropic' } });
    await openSection();
    const options = within(screen.getByLabelText('Failover provider type')).getAllByRole('option');
    expect(options.map((option) => option.textContent)).not.toContain('None');
  });

  it('uses localhost placeholder for standby whisper API URL when running in the Mac app', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(['status'], { settings: { baseUrlSource: 'app' } });
    render(
      <QueryClientProvider client={client}>
        <FailoverSection {...props({ whisper: { ...baseWhisper, enabled: true, backend: 'openai-api' } })} />
      </QueryClientProvider>,
    );
    await openSection();
    expect((screen.getByLabelText('API base URL') as HTMLInputElement).placeholder).toBe('http://localhost:8765/v1');
  });
});
