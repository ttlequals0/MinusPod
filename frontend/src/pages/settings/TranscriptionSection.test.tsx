import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import TranscriptionSection from './TranscriptionSection';
import { getWhisperCapacity } from '../../api/settings';
import { llmState } from '../../test/llmEnabled';
import { ALL_BACKENDS_AVAILABLE } from './WhisperBackendOptions';
import { expectGatedByLlm } from '../../test/llmGate';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);

vi.mock('../../api/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/settings')>()),
  getWhisperCapacity: vi.fn().mockResolvedValue({
    enabled: true, backend: 'openai-api', active: true, inactiveReason: null,
    capacity: 3, inFlight: 0, transcribingEpisodes: 0,
    maxEpisodes: { configured: 2, effective: 2 },
    chunkWorkers: { configured: 4, effective: 3 },
    worstCaseInFlight: 8, exceedsCapacity: true, leader: true,
    health: { available: false },
  }),
}));

function renderSection(
  overrides: Partial<React.ComponentProps<typeof TranscriptionSection>> = {},
  { open = true, macApp = false }: { open?: boolean; macApp?: boolean } = {},
) {
  const noop = () => {};
  const props = {
    limits: {
      whisperCpuThreads: { min: 0, max: 64, fallback: 0 },
      gpuTranscribeMaxConcurrent: { min: 1, max: 8, fallback: 1 },
      parakeetCpuWorkers: { min: 1, max: 16, fallback: 1 },
      tailRetranscribeMinSeconds: { min: 0, max: 7200, fallback: 10 },
      tailRetranscribeMaxSeconds: { min: 0, max: 7200, fallback: 600 },
    },
    whisperModel: 'small', whisperModels: [], onWhisperModelChange: noop,
    whisperBackend: 'openai-api', onWhisperBackendChange: noop,
    apiConfig: { baseUrl: 'https://whisper.example.com/v1', model: 'whisper-1' }, onApiConfigChange: noop,
    providersState: null, onProviderKeySave: noop, onProviderKeyClear: noop, onProviderKeyTest: noop,
    onConnectionTest: noop, whisperLanguage: 'en', onWhisperLanguageChange: noop,
    whisperDevice: 'cpu', onWhisperDeviceChange: noop, whisperDeviceCudaAvailable: false,
    whisperComputeType: 'auto', onWhisperComputeTypeChange: noop,
    localModelIdleUnloadSeconds: 1800, onLocalModelIdleUnloadSecondsChange: noop,
    transcribeMaxChunkSeconds: 600, onTranscribeMaxChunkSecondsChange: noop,
    transcribeConcurrentChunks: 4, onTranscribeConcurrentChunksChange: noop,
    whisperCpuThreads: 0, onWhisperCpuThreadsChange: noop, whisperCpuThreadsApplies: true,
    gpuTranscribeMaxConcurrent: 2, onGpuTranscribeMaxConcurrentChange: noop, gpuTranscribeMaxConcurrentApplies: true,
    tailRetranscribeMinSeconds: 10, onTailRetranscribeMinSecondsChange: noop,
    tailRetranscribeMaxSeconds: 600, onTailRetranscribeMaxSecondsChange: noop,
    skipSecondPass: false, onSkipSecondPassChange: noop,
    parakeetCpuWorkers: 4, onParakeetCpuWorkersChange: noop, parakeetCpuWorkersApplies: true,
    parakeetQuantization: 'auto', onParakeetQuantizationChange: noop,
    transcribeChunkOverlapSeconds: 30, onTranscribeChunkOverlapSecondsChange: noop,
    whisperApiTimeoutSeconds: 600, onWhisperApiTimeoutSecondsChange: noop,
    whisperMaxAttempts: 2, onWhisperMaxAttemptsChange: noop,
    skipFlacCompression: false, onSkipFlacCompressionChange: noop,
    transcribeRawApiChunks: false, onTranscribeRawApiChunksChange: noop,
    softTimeoutMinutes: 60, hardTimeoutMinutes: 120, softMinMinutes: 5, hardMaxMinutes: 1440,
    onSoftTimeoutChange: noop, onHardTimeoutChange: noop,
    onTimeoutsSave: noop, timeoutsSaveIsPending: false, timeoutsSaveIsSuccess: false, timeoutsError: null,
    whisperPoolEnabled: true, onWhisperPoolEnabledChange: noop,
    whisperPoolMaxRequests: 3, onWhisperPoolMaxRequestsChange: noop,
    whisperPoolMaxEpisodes: 2, onWhisperPoolMaxEpisodesChange: noop,
    ...overrides,
  } as React.ComponentProps<typeof TranscriptionSection>;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (macApp) client.setQueryData(['status'], { settings: { baseUrlSource: 'app' } });
  const result = render(<MemoryRouter><QueryClientProvider client={client}><TranscriptionSection {...props} /></QueryClientProvider></MemoryRouter>);
  // Section starts collapsed; the capacity poll only runs once visible, so
  // open it for cases that need the query to fire. Content itself stays in
  // the DOM either way (search must be able to match it while collapsed).
  if (open) {
    fireEvent.click(screen.getByRole('button', { name: 'Transcription' }));
  }
  return result;
}

describe('TranscriptionSection whisper pool', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('renders the toggle and both dials for the remote backend', async () => {
    renderSection();
    expect(screen.getByRole('switch', { name: 'Whisper pool toggle' })).toBeTruthy();
    expect((screen.getByLabelText('Max requests to backend') as HTMLInputElement).value).toBe('3');
    expect((screen.getByLabelText('Episodes at once') as HTMLInputElement).value).toBe('2');
    expect(await screen.findByText(/Up to 8 requests in flight against a cap of 3/)).toBeTruthy();
  });

  it('disables the dials while the toggle is off', () => {
    renderSection({ whisperPoolEnabled: false });
    expect((screen.getByLabelText('Max requests to backend') as HTMLInputElement).disabled).toBe(true);
  });

  it('hides the block on the local backend', () => {
    renderSection({ whisperBackend: 'local' });
    expect(screen.queryByRole('switch', { name: 'Whisper pool toggle' })).toBeNull();
  });

  it('omits the "Currently" sentence on a non-leader worker', async () => {
    vi.mocked(getWhisperCapacity).mockResolvedValueOnce({
      enabled: true, backend: 'openai-api', active: true, inactiveReason: null,
      capacity: 3, inFlight: 0, transcribingEpisodes: 0,
      maxEpisodes: { configured: 2, effective: 2 },
      chunkWorkers: { configured: 4, effective: 3 },
      worstCaseInFlight: 8, exceedsCapacity: true, leader: false,
      health: { available: false },
    });
    renderSection();
    expect(await screen.findByText(/Up to 8 requests in flight against a cap of 3/)).toBeTruthy();
    expect(screen.queryByText(/Currently/)).toBeNull();
  });

  it('keeps field labels in the DOM while collapsed, for settings search', () => {
    renderSection({}, { open: false });
    expect(screen.getByRole('button', { name: 'Transcription' }).getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByText('Chunk overlap seconds')).toBeTruthy();
  });

  it('shows the max upload attempts field next to the request timeout', () => {
    renderSection();
    expect((screen.getByLabelText('Max upload attempts') as HTMLInputElement).value).toBe('2');
  });

  it('shows the health suggestion when it differs from the configured cap', async () => {
    vi.mocked(getWhisperCapacity).mockResolvedValueOnce({
      enabled: true, backend: 'openai-api', active: true, inactiveReason: null,
      capacity: 4, inFlight: 0, transcribingEpisodes: 0,
      maxEpisodes: { configured: 2, effective: 2 },
      chunkWorkers: { configured: 4, effective: 3 },
      worstCaseInFlight: 8, exceedsCapacity: true, leader: false,
      health: {
        available: true,
        instances: [
          { instance: 'whisper-1', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
          { instance: 'whisper-2', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
          { instance: 'whisper-3', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
        ],
        suggested_max_requests: 3,
        mismatch: [],
      },
    });
    renderSection();
    expect(await screen.findByText(
      '3 instances reporting large-v3, 3 requests total. Your cap is 4.')).toBeTruthy();
  });

  it('shows a mismatch warning instead of the suggestion when instances disagree', async () => {
    vi.mocked(getWhisperCapacity).mockResolvedValueOnce({
      enabled: true, backend: 'openai-api', active: true, inactiveReason: null,
      capacity: 4, inFlight: 0, transcribingEpisodes: 0,
      maxEpisodes: { configured: 2, effective: 2 },
      chunkWorkers: { configured: 4, effective: 3 },
      worstCaseInFlight: 8, exceedsCapacity: true, leader: false,
      health: {
        available: true,
        instances: [
          { instance: 'whisper-1', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
          { instance: 'whisper-2', model: 'medium', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
        ],
        suggested_max_requests: 2,
        mismatch: ['model'],
      },
    });
    renderSection();
    expect(await screen.findByText('Instances disagree on model.')).toBeTruthy();
    expect(screen.queryByText(/requests total/)).toBeNull();
  });

  it('maps mismatch field names to human labels', async () => {
    vi.mocked(getWhisperCapacity).mockResolvedValueOnce({
      enabled: true, backend: 'openai-api', active: true, inactiveReason: null,
      capacity: 4, inFlight: 0, transcribingEpisodes: 0,
      maxEpisodes: { configured: 2, effective: 2 },
      chunkWorkers: { configured: 4, effective: 3 },
      worstCaseInFlight: 8, exceedsCapacity: true, leader: false,
      health: {
        available: true,
        instances: [
          { instance: 'whisper-1', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
          { instance: 'whisper-2', model: 'large-v3', device: 'cuda', compute_type: 'int8', batch_size: 16, max_concurrent: 1, vad_filter: true },
        ],
        suggested_max_requests: 2,
        mismatch: ['compute_type', 'device'],
      },
    });
    renderSection();
    expect(await screen.findByText('Instances disagree on compute type, device.')).toBeTruthy();
  });

  it('renders "at least N instances" when every sample was a new instance', async () => {
    vi.mocked(getWhisperCapacity).mockResolvedValueOnce({
      enabled: true, backend: 'openai-api', active: true, inactiveReason: null,
      capacity: 4, inFlight: 0, transcribingEpisodes: 0,
      maxEpisodes: { configured: 2, effective: 2 },
      chunkWorkers: { configured: 4, effective: 3 },
      worstCaseInFlight: 8, exceedsCapacity: true, leader: false,
      health: {
        available: true,
        instances: [
          { instance: 'whisper-1', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
          { instance: 'whisper-2', model: 'large-v3', device: 'cuda', compute_type: 'float16', batch_size: 16, max_concurrent: 1, vad_filter: true },
        ],
        suggested_max_requests: 2,
        mismatch: [],
        sampled_floor: true,
      },
    });
    renderSection();
    expect(await screen.findByText(
      'At least 2 instances reporting large-v3, at least 2 requests total. Your cap is 4.')).toBeTruthy();
  });
});

describe('TranscriptionSection whisper model select', () => {
  const models = [{ id: 'small', name: 'Small', vram: '~2GB', speed: '~2 min/60min', quality: 'Better' }];

  it('shows a model missing from the list as the selected option', () => {
    renderSection({ whisperBackend: 'local', whisperModel: 'distil-large-v3', whisperModels: models });
    const select = screen.getByLabelText('Whisper model') as HTMLSelectElement;
    expect(select.value).toBe('distil-large-v3');
    expect(screen.getByRole('option', { name: /distil-large-v3 \(current, not in list\)/ })).toBeDefined();
  });

  it('adds no extra option for a listed model', () => {
    renderSection({ whisperBackend: 'local', whisperModel: 'small', whisperModels: models });
    const select = screen.getByLabelText('Whisper model') as HTMLSelectElement;
    expect(select.value).toBe('small');
    expect(screen.queryByRole('option', { name: /not in list/ })).toBeNull();
  });
});

describe('TranscriptionSection parakeet backend', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('offers four backend options', () => {
    renderSection({ whisperBackend: 'local' });
    const select = screen.getByLabelText('Backend') as HTMLSelectElement;
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['local', 'parakeet', 'mlx-whisper', 'openai-api']);
    expect(screen.getByRole('option', { name: 'Local (Parakeet TDT 0.6B v3)' })).toBeDefined();
    expect(screen.getByRole('option', { name: 'Local (MLX Whisper, Apple GPU)' })).toBeDefined();
  });

  it('hides model, compute and API fields and shows the helper text', () => {
    renderSection({ whisperBackend: 'parakeet' });
    expect(screen.queryByLabelText('Whisper model')).toBeNull();
    expect(screen.queryByLabelText('API base URL')).toBeNull();
    expect(screen.queryByLabelText('GPU compute type')).toBeNull();
    expect(screen.getByText(/the model downloads on first use/)).toBeDefined();
  });
});

describe('TranscriptionSection mlx-whisper backend', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('shows the model select and the Apple GPU help, with no device, compute type or GPU concurrency', () => {
    renderSection({ whisperBackend: 'mlx-whisper' });
    expect(screen.getByLabelText('Whisper model')).toBeDefined();
    expect(screen.getByText(/Runs on the Apple GPU of this Mac; the model downloads on first use/)).toBeDefined();
    expect(screen.getByText(/always runs on the Apple GPU, so the device setting does not apply/)).toBeDefined();
    expect(screen.queryByLabelText('Device')).toBeNull();
    expect(screen.queryByLabelText('GPU compute type')).toBeNull();
    expect(screen.queryByLabelText('API base URL')).toBeNull();
    expect(screen.queryByLabelText('Concurrent GPU decodes')).toBeNull();
    expect(screen.getByLabelText('Unload idle model after (seconds)')).toBeDefined();
  });

  it('reports a backend change to mlx-whisper', () => {
    const onWhisperBackendChange = vi.fn();
    renderSection({ whisperBackend: 'local', onWhisperBackendChange });
    fireEvent.change(screen.getByLabelText('Backend'), { target: { value: 'mlx-whisper' } });
    expect(onWhisperBackendChange).toHaveBeenCalledWith('mlx-whisper');
  });

  it('disables the option and says it needs an Apple silicon Mac when not installed', () => {
    renderSection({ whisperBackend: 'local', availability: { ...ALL_BACKENDS_AVAILABLE, mlx: false } });
    const option = screen.getByRole('option', { name: /MLX Whisper/ }) as HTMLOptionElement;
    expect(option.disabled).toBe(true);
    expect(option.textContent).toBe('Local (MLX Whisper, Apple GPU) - not installed');
    expect(screen.getByText(/does not include MLX Whisper \(Apple silicon Macs only\), so it cannot be selected/)).toBeTruthy();
  });

  it('keeps the option enabled when installed', () => {
    renderSection({ whisperBackend: 'local', availability: ALL_BACKENDS_AVAILABLE });
    expect((screen.getByRole('option', { name: /MLX Whisper/ }) as HTMLOptionElement).disabled).toBe(false);
  });
});

describe('TranscriptionSection idle unload', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('commits a new value for the local backends', () => {
    const onChange = vi.fn();
    renderSection({ whisperBackend: 'local', localModelIdleUnloadSeconds: 1800, onLocalModelIdleUnloadSecondsChange: onChange });
    const input = screen.getByLabelText('Unload idle model after (seconds)') as HTMLInputElement;
    expect(input.value).toBe('1800');
    expect(input.getAttribute('aria-describedby')).toBe('localModelIdleUnloadSeconds-help');
    expect(document.getElementById('localModelIdleUnloadSeconds-help')?.textContent).toMatch(/pausing that worker a few seconds\. Default 1800\.$/);
    fireEvent.change(input, { target: { value: '60' } });
    fireEvent.blur(input);
    expect(onChange).toHaveBeenCalledWith(60);
  });

  it('shows for parakeet and hides for the remote API', () => {
    const { unmount } = renderSection({ whisperBackend: 'parakeet' });
    expect(screen.getByLabelText('Unload idle model after (seconds)')).toBeDefined();
    unmount();
    renderSection({ whisperBackend: 'openai-api' });
    expect(screen.queryByLabelText('Unload idle model after (seconds)')).toBeNull();
  });
});

describe('TranscriptionSection raw MP3 chunks toggle', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('reports the change to the parent', () => {
    const onChange = vi.fn();
    renderSection({ transcribeRawApiChunks: false, onTranscribeRawApiChunksChange: onChange });
    const toggle = screen.getByRole('switch', { name: 'Send raw MP3 chunks disabled' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    fireEvent.click(toggle);
    expect(onChange).toHaveBeenCalledWith(true);
  });
});

describe('TranscriptionSection parallel decode workers', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('shows the stored value and no hint when it applies', () => {
    renderSection({ whisperBackend: 'parakeet' });
    expect((screen.getByLabelText('Parallel decode workers') as HTMLInputElement).value).toBe('4');
    expect(screen.queryByText(/This has no effect/)).toBeNull();
  });

  it('commits an edited value', () => {
    const onParakeetCpuWorkersChange = vi.fn();
    renderSection({ whisperBackend: 'parakeet', onParakeetCpuWorkersChange });
    fireEvent.change(screen.getByLabelText('Parallel decode workers'), { target: { value: '6' } });
    expect(onParakeetCpuWorkersChange).toHaveBeenCalledWith(6);
  });

  it('explains the GPU case on the Parakeet backend', () => {
    renderSection({ whisperBackend: 'parakeet', parakeetCpuWorkersApplies: false });
    expect(screen.getByText(/no effect on a GPU/)).toBeTruthy();
  });

  it('explains the backend case and keeps the control visible', () => {
    renderSection({ whisperBackend: 'local', parakeetCpuWorkersApplies: false });
    expect(screen.getByText(/no effect unless the backend is Parakeet running on CPU/)).toBeTruthy();
    expect(screen.getByLabelText('Parallel decode workers')).toBeTruthy();
  });
});

describe('TranscriptionSection Parakeet quantization', () => {
  it('commits a selected precision on the Parakeet backend', () => {
    const onParakeetQuantizationChange = vi.fn();
    renderSection({ whisperBackend: 'parakeet', parakeetQuantization: 'auto', onParakeetQuantizationChange });
    fireEvent.change(screen.getByLabelText('Parakeet precision'), { target: { value: 'fp32' } });
    expect(onParakeetQuantizationChange).toHaveBeenCalledWith('fp32');
  });

  it('hides Parakeet precision when faster-whisper is selected', () => {
    renderSection({ whisperBackend: 'local' });
    expect(screen.queryByLabelText('Parakeet precision')).toBeNull();
  });
});

describe('TranscriptionSection verification pass default', () => {
  beforeEach(() => {
    localStorage.clear();
    llmState.enabled = true;
  });

  it('shows the stored choice and reports a change', () => {
    const onSkipSecondPassChange = vi.fn();
    renderSection({ skipSecondPass: true, onSkipSecondPassChange });
    const select = screen.getByLabelText('Verification pass by default') as HTMLSelectElement;
    expect(select.value).toBe('skip');
    fireEvent.change(select, { target: { value: 'run' } });
    expect(onSkipSecondPassChange).toHaveBeenCalledWith(false);
  });

  it('is disabled with the reason when the LLM provider is None', () => {
    llmState.enabled = false;
    renderSection();
    expectGatedByLlm(screen.getByLabelText('Verification pass by default'));
    llmState.enabled = true;
  });
});

describe('TranscriptionSection tail re-transcription window', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('shows both bounds and commits an edit', () => {
    const onTailRetranscribeMaxSecondsChange = vi.fn();
    renderSection({ onTailRetranscribeMaxSecondsChange });
    expect((screen.getByLabelText('Tail re-run minimum') as HTMLInputElement).value).toBe('10');
    const max = screen.getByLabelText('Tail re-run maximum') as HTMLInputElement;
    expect(max.value).toBe('600');
    fireEvent.change(max, { target: { value: '300' } });
    expect(onTailRetranscribeMaxSecondsChange).toHaveBeenCalledWith(300);
  });
});

describe('TranscriptionSection concurrent GPU decodes', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('shows the value for a local backend and commits an edit', () => {
    const onGpuTranscribeMaxConcurrentChange = vi.fn();
    renderSection({ whisperBackend: 'local', onGpuTranscribeMaxConcurrentChange });
    const input = screen.getByLabelText('Concurrent GPU decodes') as HTMLInputElement;
    expect(input.value).toBe('2');
    expect(screen.queryByText(/no effect while transcription runs on the CPU/)).toBeNull();
    fireEvent.change(input, { target: { value: '3' } });
    expect(onGpuTranscribeMaxConcurrentChange).toHaveBeenCalledWith(3);
  });

  it('explains the CPU case and hides for the remote API', () => {
    renderSection({ whisperBackend: 'local', gpuTranscribeMaxConcurrentApplies: false });
    expect(screen.getByText(/no effect while transcription runs on the CPU/)).toBeTruthy();
  });

  it('is not shown for the remote API backend', () => {
    renderSection({ whisperBackend: 'openai-api' });
    expect(screen.queryByLabelText('Concurrent GPU decodes')).toBeNull();
  });
});

describe('TranscriptionSection CPU threads', () => {
  it('commits a value inside 0 to 64 and clamps one outside it', () => {
    const onWhisperCpuThreadsChange = vi.fn();
    renderSection({ whisperBackend: 'local', whisperCpuThreads: 0, onWhisperCpuThreadsChange });
    const input = screen.getByLabelText('CPU threads') as HTMLInputElement;
    expect(input.value).toBe('0');
    expect(screen.getByText(/0 uses 4\./)).toBeTruthy();
    fireEvent.change(input, { target: { value: '6' } });
    expect(onWhisperCpuThreadsChange).toHaveBeenLastCalledWith(6);
    fireEvent.change(input, { target: { value: '99' } });
    expect(onWhisperCpuThreadsChange).not.toHaveBeenCalledWith(99);
  });

  it.each([
    ['openai-api', true],
    ['parakeet', true],
    ['local', false],
  ])('is hidden for backend %s when applies is %s', (whisperBackend, applies) => {
    renderSection({ whisperBackend, whisperCpuThreadsApplies: applies } as never);
    expect(screen.queryByLabelText('CPU threads')).toBeNull();
  });
});

describe('TranscriptionSection device and failover link', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('disables CUDA with the reason when no GPU is available', () => {
    renderSection({ whisperBackend: 'local' });
    const cuda = screen.getByRole('option', { name: /GPU \(CUDA\)/ }) as HTMLOptionElement;
    expect(cuda.disabled).toBe(true);
    expect(screen.getByText(/no usable GPU, so CUDA cannot be selected/)).toBeTruthy();
  });

  it('enables CUDA when a GPU is available and reports a change', () => {
    const onWhisperDeviceChange = vi.fn();
    renderSection({ whisperBackend: 'parakeet', whisperDeviceCudaAvailable: true, onWhisperDeviceChange });
    expect((screen.getByRole('option', { name: 'GPU (CUDA)' }) as HTMLOptionElement).disabled).toBe(false);
    fireEvent.change(screen.getByLabelText('Device'), { target: { value: 'cuda' } });
    expect(onWhisperDeviceChange).toHaveBeenCalledWith('cuda');
  });

  it('disables the local backend that is not installed and says why', () => {
    renderSection({ whisperBackend: 'parakeet', availability: { ...ALL_BACKENDS_AVAILABLE, local: false } });
    expect((screen.getByRole('option', { name: /faster-whisper/ }) as HTMLOptionElement).disabled).toBe(true);
    expect(screen.getByRole('option', { name: /faster-whisper/ }).textContent).toContain('not installed');
    expect((screen.getByRole('option', { name: /Parakeet/ }) as HTMLOptionElement).disabled).toBe(false);
    expect(screen.getByText(/does not include faster-whisper, so it cannot be selected/)).toBeTruthy();
  });

  it('disables Parakeet when its packages are missing', () => {
    renderSection({ availability: { ...ALL_BACKENDS_AVAILABLE, parakeet: false } });
    expect((screen.getByRole('option', { name: /Parakeet/ }) as HTMLOptionElement).disabled).toBe(true);
    expect(screen.getByText(/does not include Parakeet/)).toBeTruthy();
  });

  it('leaves only the remote API selectable when neither local backend is installed', () => {
    renderSection({
      whisperBackend: 'openai-api', availability: { local: false, parakeet: false, mlx: false },
    });
    expect(screen.getByText(/no local transcription packages/)).toBeTruthy();
    expect((screen.getByRole('option', { name: /Remote API/ }) as HTMLOptionElement).disabled).toBe(false);
  });

  it('shows no availability note when both local backends are installed', () => {
    renderSection();
    expect(screen.queryByText(/so it cannot be selected|no local transcription packages/)).toBeNull();
    expect((screen.getByRole('option', { name: 'Local (faster-whisper)' }) as HTMLOptionElement).disabled).toBe(false);
  });

  it('is hidden for the remote API backend', () => {
    renderSection({ whisperBackend: 'openai-api' });
    expect(screen.queryByLabelText('Device')).toBeNull();
  });

  it('links to the Failover section', () => {
    renderSection();
    expect(screen.getByRole('link', { name: 'Failover' }).getAttribute('href')).toBe('/settings#failover');
  });

  it('uses Mac-aware copy for device, Parakeet precision, and API base URL placeholder when baseUrlSource is app', () => {
    renderSection({ whisperBackend: 'parakeet', apiConfig: { baseUrl: '', model: 'whisper-1' } }, { macApp: true });
    expect(screen.getByRole('option', { name: 'GPU (CUDA), unavailable' })).toBeTruthy();
    expect(screen.getByText(/Parakeet runs on this Mac's CPU\. Choose MLX Whisper above to use the Apple GPU\./)).toBeTruthy();
    expect(screen.getByRole('option', { name: 'fp32 (full precision, higher RAM and disk)' })).toBeTruthy();
    expect(screen.getByText(/Auto uses the compact int8 model on this Mac/)).toBeTruthy();
  });

  it('uses localhost placeholder for remote API base URL when running in the Mac app', () => {
    renderSection({ whisperBackend: 'openai-api', apiConfig: { baseUrl: '', model: 'whisper-1' } }, { macApp: true });
    expect((screen.getByLabelText('API base URL') as HTMLInputElement).placeholder).toBe('http://localhost:8765/v1');
  });
});
