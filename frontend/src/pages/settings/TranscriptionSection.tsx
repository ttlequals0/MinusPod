import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { WHISPER_BACKENDS, type WhisperModel, type WhisperBackend, type WhisperApiConfig, type WhisperHealthProbe } from '../../api/types';
import { getWhisperCapacity } from '../../api/settings';
import CollapsibleSection, {
  useCollapsibleOpen, useSectionVisible,
} from '../../components/CollapsibleSection';
import ConnectionTestButton from './ConnectionTestButton';
import LanguageCombobox from '../../components/LanguageCombobox';
import NumberInput from '../../components/NumberInput';
import ToggleSwitch from '../../components/ToggleSwitch';
import ProviderKeyField from './ProviderKeyField';
import { ALL_BACKENDS_AVAILABLE, WhisperBackendOptions, backendAvailabilityHelp, type BackendAvailability } from './WhisperBackendOptions';
import SavedBadge from './SavedBadge';
import type { ProviderName, ProviderStatus, ProviderTestResult, ProvidersResponse, ConnectionTestResult } from '../../api/providers';
import { btnLg, btnPrimary } from '../../components/buttonStyles';
import { focusRing, inputBase, selectBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { DemoDisabled } from '../../components/DemoDisabled';
import { LlmGate } from './LlmGate';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';
import { useIsMacApp } from '../../hooks/useIsMacApp';

export interface NumberLimits {
  min: number;
  max: number;
  fallback: number;
}

export interface TranscriptionLimits {
  whisperCpuThreads: NumberLimits;
  gpuTranscribeMaxConcurrent: NumberLimits;
  parakeetCpuWorkers: NumberLimits;
  tailRetranscribeMinSeconds: NumberLimits;
  tailRetranscribeMaxSeconds: NumberLimits;
}

// Label, number input and optional unit on one wrapping row; the caller renders the help text with helpId.
function NumberRow({ id, label, value, limits, onCommit, helpId, unit }: {
  id: string;
  label: string;
  value: number;
  limits: NumberLimits;
  onCommit: (value: number) => void;
  helpId: string;
  unit?: string;
}) {
  const fractional = unit !== undefined;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <label htmlFor={id} className={`${labelBase} mb-0! w-44`}>
        {label}
      </label>
      <NumberInput
        id={id}
        value={value}
        min={limits.min}
        max={limits.max}
        fallback={limits.fallback}
        step={fractional ? 'any' : undefined}
        parse={(s) => (fractional ? parseFloat(s) : parseInt(s, 10))}
        onCommit={onCommit}
        ariaDescribedBy={helpId}
      />
      {unit && <span className="text-sm text-muted-foreground">{unit}</span>}
    </div>
  );
}

interface TranscriptionSectionProps {
  limits: TranscriptionLimits;
  whisperModel: string;
  whisperModels: WhisperModel[] | undefined;
  onWhisperModelChange: (model: string) => void;
  whisperBackend: WhisperBackend;
  onWhisperBackendChange: (backend: WhisperBackend) => void;
  apiConfig: WhisperApiConfig;
  onApiConfigChange: (field: keyof WhisperApiConfig, value: string) => void;
  providersState: ProvidersResponse | null;
  onProviderKeySave: (provider: ProviderName, apiKey: string) => Promise<void>;
  onProviderKeyClear: (provider: ProviderName) => Promise<void>;
  onProviderKeyTest: (provider: ProviderName) => Promise<ProviderTestResult>;
  onProviderHeadersChange: (provider: ProviderName, headers: Record<string, string | null>) => Promise<void>;
  onConnectionTest: (baseUrl: string, model: string, skipFlacCompression: boolean) => Promise<ConnectionTestResult>;
  whisperLanguage: string;
  onWhisperLanguageChange: (language: string) => void;
  whisperDevice: string;
  onWhisperDeviceChange: (device: string) => void;
  whisperDeviceCudaAvailable: boolean;
  availability?: BackendAvailability;
  whisperComputeType: string;
  onWhisperComputeTypeChange: (computeType: string) => void;
  localModelIdleUnloadSeconds: number;
  onLocalModelIdleUnloadSecondsChange: (value: number) => void;
  transcribeMaxChunkSeconds: number;
  onTranscribeMaxChunkSecondsChange: (value: number) => void;
  transcribeConcurrentChunks: number;
  onTranscribeConcurrentChunksChange: (value: number) => void;
  whisperCpuThreads: number;
  onWhisperCpuThreadsChange: (value: number) => void;
  whisperCpuThreadsApplies: boolean;
  gpuTranscribeMaxConcurrent: number;
  onGpuTranscribeMaxConcurrentChange: (value: number) => void;
  gpuTranscribeMaxConcurrentApplies: boolean;
  tailRetranscribeMinSeconds: number;
  onTailRetranscribeMinSecondsChange: (value: number) => void;
  tailRetranscribeMaxSeconds: number;
  onTailRetranscribeMaxSecondsChange: (value: number) => void;
  skipSecondPass: boolean;
  onSkipSecondPassChange: (enabled: boolean) => void;
  parakeetCpuWorkers: number;
  onParakeetCpuWorkersChange: (value: number) => void;
  parakeetCpuWorkersApplies: boolean;
  parakeetQuantization: string;
  onParakeetQuantizationChange: (value: string) => void;
  transcribeChunkOverlapSeconds: number;
  whisperApiTimeoutSeconds: number;
  onWhisperApiTimeoutSecondsChange: (value: number) => void;
  whisperMaxAttempts: number;
  onWhisperMaxAttemptsChange: (value: number) => void;
  onTranscribeChunkOverlapSecondsChange: (value: number) => void;
  skipFlacCompression: boolean;
  onSkipFlacCompressionChange: (value: boolean) => void;
  transcribeRawApiChunks: boolean;
  onTranscribeRawApiChunksChange: (value: boolean) => void;
  whisperPoolEnabled: boolean;
  onWhisperPoolEnabledChange: (value: boolean) => void;
  whisperPoolMaxRequests: number;
  onWhisperPoolMaxRequestsChange: (value: number) => void;
  whisperPoolMaxEpisodes: number;
  onWhisperPoolMaxEpisodesChange: (value: number) => void;
  softTimeoutMinutes: number;
  hardTimeoutMinutes: number;
  softMinMinutes: number;
  hardMaxMinutes: number;
  onSoftTimeoutChange: (minutes: number) => void;
  onHardTimeoutChange: (minutes: number) => void;
  onTimeoutsSave: () => void;
  timeoutsSaveIsPending: boolean;
  timeoutsSaveIsSuccess: boolean;
  timeoutsError: string | null;
}

const NONE_STATUS: ProviderStatus = { configured: false, source: 'none' };
const STORAGE_KEY = 'settings-section-transcription';

function TranscriptionSection({
  limits,
  whisperModel,
  whisperModels,
  onWhisperModelChange,
  whisperBackend,
  onWhisperBackendChange,
  apiConfig,
  onApiConfigChange,
  providersState,
  onProviderKeySave,
  onProviderKeyClear,
  onProviderKeyTest,
  onProviderHeadersChange,
  onConnectionTest,
  whisperLanguage,
  onWhisperLanguageChange,
  whisperDevice,
  onWhisperDeviceChange,
  whisperDeviceCudaAvailable,
  availability = ALL_BACKENDS_AVAILABLE,
  whisperComputeType,
  onWhisperComputeTypeChange,
  localModelIdleUnloadSeconds,
  onLocalModelIdleUnloadSecondsChange,
  transcribeMaxChunkSeconds,
  onTranscribeMaxChunkSecondsChange,
  transcribeConcurrentChunks,
  onTranscribeConcurrentChunksChange,
  whisperCpuThreads,
  onWhisperCpuThreadsChange,
  whisperCpuThreadsApplies,
  gpuTranscribeMaxConcurrent,
  onGpuTranscribeMaxConcurrentChange,
  gpuTranscribeMaxConcurrentApplies,
  tailRetranscribeMinSeconds,
  onTailRetranscribeMinSecondsChange,
  tailRetranscribeMaxSeconds,
  onTailRetranscribeMaxSecondsChange,
  skipSecondPass,
  onSkipSecondPassChange,
  parakeetCpuWorkers,
  onParakeetCpuWorkersChange,
  parakeetCpuWorkersApplies,
  parakeetQuantization,
  onParakeetQuantizationChange,
  transcribeChunkOverlapSeconds,
  onTranscribeChunkOverlapSecondsChange,
  whisperApiTimeoutSeconds,
  onWhisperApiTimeoutSecondsChange,
  whisperMaxAttempts,
  onWhisperMaxAttemptsChange,
  skipFlacCompression,
  onSkipFlacCompressionChange,
  transcribeRawApiChunks,
  onTranscribeRawApiChunksChange,
  whisperPoolEnabled,
  onWhisperPoolEnabledChange,
  whisperPoolMaxRequests,
  onWhisperPoolMaxRequestsChange,
  whisperPoolMaxEpisodes,
  onWhisperPoolMaxEpisodesChange,
  softTimeoutMinutes,
  hardTimeoutMinutes,
  softMinMinutes,
  hardMaxMinutes,
  onSoftTimeoutChange,
  onHardTimeoutChange,
  onTimeoutsSave,
  timeoutsSaveIsPending,
  timeoutsSaveIsSuccess,
  timeoutsError,
}: TranscriptionSectionProps) {
  const whisperStatus = providersState?.whisper ?? NONE_STATUS;
  const availabilityHelp = backendAvailabilityHelp(availability);
  const cryptoReady = providersState?.cryptoReady ?? false;
  // Capacity poll should only run while the section is on screen, but its
  // fields must stay in the DOM while collapsed so settings search can
  // still match "whisper", "chunk", "overlap", etc.
  const [open, setOpen] = useCollapsibleOpen(STORAGE_KEY);
  const visible = useSectionVisible(STORAGE_KEY, open);
  const llmEnabled = useLlmEnabled();
  const isMacApp = useIsMacApp();
  return (
    <CollapsibleSection title="Transcription" storageKey={STORAGE_KEY} onToggle={setOpen}>
      <div className="space-y-4">
        <div>
          <label htmlFor="whisperBackend" className={labelBase}>
            Backend
          </label>
          <select
            id="whisperBackend"
            value={whisperBackend}
            onChange={(e) => onWhisperBackendChange(e.target.value as WhisperBackend)}
            className={`w-full ${selectBase}`}
          >
            <WhisperBackendOptions availability={availability} />
          </select>
          {availabilityHelp && (
            <p className="mt-1 text-sm text-muted-foreground">{availabilityHelp}</p>
          )}
          {whisperBackend === WHISPER_BACKENDS.PARAKEET && (
            <p className="mt-1 text-sm text-muted-foreground">
              Runs locally on the configured device; the model downloads on first use. English transcripts drop words in other scripts.
            </p>
          )}
          {whisperBackend === WHISPER_BACKENDS.MLX && (
            <p className="mt-1 text-sm text-muted-foreground">
              Runs on the Apple GPU of this Mac; the model downloads on first use. Needs an Apple silicon Mac.
            </p>
          )}
        </div>

        {whisperBackend === WHISPER_BACKENDS.MLX && (
          <p className="pt-2 border-t border-border text-sm text-muted-foreground">
            MLX Whisper always runs on the Apple GPU, so the device setting does not apply.
          </p>
        )}

        {whisperBackend !== WHISPER_BACKENDS.OPENAI_API && whisperBackend !== WHISPER_BACKENDS.MLX && (
          <div className="pt-2 border-t border-border">
            <label htmlFor="whisperDevice" className={labelBase}>
              Device
            </label>
            <select
              id="whisperDevice"
              value={whisperDevice || 'cpu'}
              onChange={(e) => onWhisperDeviceChange(e.target.value)}
              className={`w-full ${selectBase}`}
              aria-describedby="whisperDevice-help"
            >
              <option value="auto">Auto (GPU when one is available)</option>
              <option value="cpu">CPU</option>
              <option value="cuda" disabled={!whisperDeviceCudaAvailable}>
                {whisperDeviceCudaAvailable ? 'GPU (CUDA)' : isMacApp ? 'GPU (CUDA), unavailable' : 'GPU (CUDA) - no GPU available'}
              </option>
            </select>
            <p id="whisperDevice-help" className="mt-1 text-sm text-muted-foreground">
              Applies to faster-whisper and Parakeet. Changing it reloads the model on the next transcription; one already running finishes where it started.
              {!whisperDeviceCudaAvailable && (
                isMacApp
                  ? " Parakeet runs on this Mac's CPU. Choose MLX Whisper above to use the Apple GPU."
                  : ' This container has no usable GPU, so CUDA cannot be selected.'
              )}
            </p>
          </div>
        )}

        {(whisperBackend === WHISPER_BACKENDS.LOCAL || whisperBackend === WHISPER_BACKENDS.MLX) && (
          <div>
            <label htmlFor="whisperModel" className={labelBase}>
              Whisper model
            </label>
            <select
              id="whisperModel"
              value={whisperModel}
              onChange={(e) => onWhisperModelChange(e.target.value)}
              className={`w-full ${selectBase}`}
              aria-describedby="whisperModel-help"
            >
              {/* WHISPER_MODEL accepts ids this list omits (distil, HF repos);
                  without an option the select would show the first entry instead. */}
              {whisperModel && whisperModels && !whisperModels.some((m) => m.id === whisperModel) && (
                <option value={whisperModel}>{whisperModel} (current, not in list)</option>
              )}
              {whisperModels?.map((model) => (
                <option key={model.id} value={model.id}>
                  {model.name} - {model.vram} VRAM, {model.quality}
                </option>
              ))}
            </select>
            <p id="whisperModel-help" className="mt-1 text-sm text-muted-foreground">
              Larger models transcribe better but need more GPU memory
            </p>
            {whisperModels && (
              <div className="mt-3 text-xs text-muted-foreground">
                <span className="font-medium">Current:</span> {whisperModels.find(m => m.id === whisperModel)?.speed || ''}
              </div>
            )}
          </div>
        )}

        {whisperBackend === WHISPER_BACKENDS.LOCAL && (
          <div className="pt-2 border-t border-border">
            <label htmlFor="whisperComputeType" className={labelBase}>
              GPU compute type
            </label>
            <select
              id="whisperComputeType"
              value={whisperComputeType || 'auto'}
              onChange={(e) => onWhisperComputeTypeChange(e.target.value)}
              className={`w-full ${selectBase}`}
              aria-describedby="whisperComputeType-help"
            >
              <option value="auto">Auto (float16 on CUDA, int8 on CPU)</option>
              <option value="float16">float16 (Volta and newer: V100, RTX 20xx+, A100, H100)</option>
              <option value="int8_float16">int8_float16 (Volta and newer; lower VRAM)</option>
              <option value="int8">int8 (universal; Pascal GTX 10xx should pick this)</option>
              <option value="float32">float32 (Maxwell GTX 9xx or Pascal P100)</option>
            </select>
            <p id="whisperComputeType-help" className="mt-1 text-sm text-muted-foreground">
              Older GPUs (Pascal, Maxwell) cannot run float16. On init failure the server retries int8_float16, then int8, then float32 automatically. See the README &quot;GPU Compute Type&quot; section for a per-GPU table.
            </p>
          </div>
        )}

        {whisperBackend === WHISPER_BACKENDS.PARAKEET && (
          <div className="pt-2 border-t border-border">
            <label htmlFor="parakeetQuantization" className={labelBase}>
              Parakeet precision
            </label>
            <select
              id="parakeetQuantization"
              value={parakeetQuantization || 'auto'}
              onChange={(e) => onParakeetQuantizationChange(e.target.value)}
              className={`w-full ${selectBase}`}
              aria-describedby="parakeetQuantization-help"
            >
              <option value="auto">{isMacApp ? 'Auto (int8 on this Mac)' : 'Auto (fp32 on CUDA, int8 on CPU)'}</option>
              <option value="int8">int8 (smaller download, lower RAM)</option>
              <option value="fp32">
                {isMacApp
                  ? 'fp32 (full precision, higher RAM and disk)'
                  : 'fp32 (unquantized; fixes garbled int8 on older AVX2-only CPUs)'}
              </option>
            </select>
            <p id="parakeetQuantization-help" className="mt-1 text-sm text-muted-foreground">
              {isMacApp
                ? 'Auto uses the compact int8 model on this Mac. Choose fp32 only if transcripts look garbled; it uses about 2.4 GB of disk and 3.1 GB of RAM.'
                : 'Choose unquantized fp32 if int8 produces garbled or truncated text on CPUs without VNNI (e.g., Intel Skylake). fp32 uses about 2.4 GB of disk and 3.1 GB of RAM.'}
            </p>
          </div>
        )}

        {whisperBackend === WHISPER_BACKENDS.LOCAL && whisperCpuThreadsApplies && (
          <div className="pt-2 border-t border-border">
            <NumberRow
              id="whisperCpuThreads"
              label="CPU threads"
              value={whisperCpuThreads}
              limits={limits.whisperCpuThreads}
              onCommit={onWhisperCpuThreadsChange}
              helpId="whisperCpuThreads-help"
            />
            <p id="whisperCpuThreads-help" className="mt-1 text-sm text-muted-foreground">
              CPU threads for local transcription. 0 uses 4. More helps on machines with spare cores, and slows down when they are busy.
            </p>
          </div>
        )}

        <div className="pt-2 border-t border-border">
          <label htmlFor="whisperLanguage" className={labelBase}>
            Language
          </label>
          <LanguageCombobox
            id="whisperLanguage"
            value={whisperLanguage || 'en'}
            onChange={onWhisperLanguageChange}
          />
          <p className="mt-1 text-sm text-muted-foreground">
            Pinning a language keeps Whisper from misdetecting on music intros. Pick Auto-detect for multilingual podcasts. See
            {' '}<a href="https://whisper-api.com/docs/languages/" target="_blank" rel="noreferrer" className={`underline hover:text-foreground ${focusRing}`}>supported languages</a>.
          </p>
        </div>

        {whisperBackend === WHISPER_BACKENDS.OPENAI_API && (
          <>
            <div>
              <label htmlFor="whisperApiBaseUrl" className={labelBase}>
                API base URL
              </label>
              <input
                type="text"
                id="whisperApiBaseUrl"
                value={apiConfig.baseUrl}
                onChange={(e) => onApiConfigChange('baseUrl', e.target.value)}
                placeholder={isMacApp ? 'http://localhost:8765/v1' : 'http://host.docker.internal:8765/v1'}
                className={`${inputBase} w-full font-mono`}
                aria-describedby="whisperApiBaseUrl-help"
              />
              <p id="whisperApiBaseUrl-help" className="mt-1 text-sm text-muted-foreground">
                OpenAI-compatible transcription endpoint (e.g. whisper.cpp, Groq, OpenAI)
              </p>
              <ConnectionTestButton
                key={`${apiConfig.baseUrl}|${apiConfig.model}|${skipFlacCompression}|${whisperStatus.configured}`}
                onTest={() => onConnectionTest(apiConfig.baseUrl, apiConfig.model, skipFlacCompression)}
                busyHint="Sending a short audio sample. This can take up to 30 seconds."
              />
            </div>

            <ProviderKeyField
              provider="whisper"
              status={whisperStatus}
              cryptoReady={cryptoReady}
              placeholder="(optional - leave blank if not required)"
              label="API Key"
              onSave={onProviderKeySave}
              onClear={onProviderKeyClear}
              onTest={onProviderKeyTest}
              headerNames={whisperStatus.headerNames}
              onHeadersChange={(headers) => onProviderHeadersChange('whisper', headers)}
            />

            <div>
              <label htmlFor="whisperApiModel" className={labelBase}>
                Model name
              </label>
              <input
                type="text"
                id="whisperApiModel"
                value={apiConfig.model}
                onChange={(e) => onApiConfigChange('model', e.target.value)}
                placeholder="whisper-1"
                className={`${inputBase} w-full font-mono`}
                aria-describedby="whisperApiModel-help"
              />
              <p id="whisperApiModel-help" className="mt-1 text-sm text-muted-foreground">
                Model identifier sent to the API (e.g. whisper-1, whisper-large-v3-turbo)
              </p>
            </div>

            <div className="pt-2 border-t border-border">
              <h4 className={`${subHeading} mb-3`}>Parallel chunked transcription</h4>
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="transcribeMaxChunkSeconds" className={`${labelBase} mb-0! w-44`}>
                    Max chunk seconds
                  </label>
                  <NumberInput
                    id="transcribeMaxChunkSeconds"
                    value={transcribeMaxChunkSeconds}
                    min={1}
                    max={7200}
                    fallback={600}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onTranscribeMaxChunkSecondsChange}
                  />
                  <span className="text-sm text-muted-foreground">600 for Whisper, 28 for Parakeet</span>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="transcribeConcurrentChunks" className={`${labelBase} mb-0! w-44`}>
                    Concurrent chunks
                  </label>
                  <NumberInput
                    id="transcribeConcurrentChunks"
                    value={transcribeConcurrentChunks}
                    min={1}
                    max={32}
                    fallback={4}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onTranscribeConcurrentChunksChange}
                  />
                  <span className="text-sm text-muted-foreground">match backend's worker count</span>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="transcribeChunkOverlapSeconds" className={`${labelBase} mb-0! w-44`}>
                    Chunk overlap seconds
                  </label>
                  <NumberInput
                    id="transcribeChunkOverlapSeconds"
                    value={transcribeChunkOverlapSeconds}
                    min={1}
                    max={600}
                    fallback={30}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onTranscribeChunkOverlapSecondsChange}
                  />
                  <span className="text-sm text-muted-foreground">for word-boundary dedupe</span>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="whisperApiTimeoutSeconds" className={`${labelBase} mb-0! w-44`}>
                    Request timeout
                  </label>
                  <NumberInput
                    id="whisperApiTimeoutSeconds"
                    value={whisperApiTimeoutSeconds}
                    min={30}
                    max={3600}
                    fallback={600}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onWhisperApiTimeoutSecondsChange}
                  />
                  <span className="text-sm text-muted-foreground">seconds to wait per chunk</span>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="whisperMaxAttempts" className={`${labelBase} mb-0! w-44`}>
                    Max upload attempts
                  </label>
                  <NumberInput
                    id="whisperMaxAttempts"
                    value={whisperMaxAttempts}
                    min={1}
                    max={10}
                    fallback={2}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onWhisperMaxAttemptsChange}
                  />
                  <span className="text-sm text-muted-foreground">retries on a failed upload</span>
                </div>
                <p className="text-xs text-muted-foreground">
                  Chunk size and overlap for parallel API requests, sent as max plus overlap (30s cap: use 28 and 1). Zero segments means the request timed out.
                </p>
              </div>
            </div>

            <div className="pt-2 border-t border-border">
              <h4 className={`${subHeading} mb-3`}>Whisper pool</h4>
              <label className="flex items-center gap-3 cursor-pointer">
                <ToggleSwitch
                  checked={whisperPoolEnabled}
                  onChange={onWhisperPoolEnabledChange}
                  ariaLabel="Whisper pool toggle"
                />
                <span className="text-sm font-medium text-foreground">
                  Process several episodes at once on the remote Whisper backend
                </span>
              </label>
              <p className="mt-2 text-sm text-muted-foreground">
                Runs up to the number of episodes below at once, sharing one request cap. Set the cap to what your backend accepts.
              </p>
              <div className="space-y-3 mt-3">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="whisperPoolMaxRequests" className={`${labelBase} mb-0! w-44`}>
                    Max requests to backend
                  </label>
                  {/* Bounds mirror WHISPER_POOL_MAX_REQUESTS_RANGE in src/config.py. */}
                  <NumberInput
                    id="whisperPoolMaxRequests"
                    value={whisperPoolMaxRequests}
                    min={1}
                    max={64}
                    fallback={4}
                    disabled={!whisperPoolEnabled}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onWhisperPoolMaxRequestsChange}
                  />
                  <span className="text-sm text-muted-foreground">across all running episodes</span>
                </div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <label htmlFor="whisperPoolMaxEpisodes" className={`${labelBase} mb-0! w-44`}>
                    Episodes at once
                  </label>
                  {/* Bounds mirror WHISPER_POOL_MAX_EPISODES_RANGE in src/config.py. */}
                  <NumberInput
                    id="whisperPoolMaxEpisodes"
                    value={whisperPoolMaxEpisodes}
                    min={1}
                    max={16}
                    fallback={1}
                    disabled={!whisperPoolEnabled}
                    parse={(s) => parseInt(s, 10)}
                    onCommit={onWhisperPoolMaxEpisodesChange}
                  />
                  <span className="text-sm text-muted-foreground">each keeps at least one request slot</span>
                </div>
                <WhisperCapacityLine enabled={whisperPoolEnabled} visible={visible} />
              </div>
            </div>

          </>
        )}

        <div className="pt-2 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={skipFlacCompression}
              onChange={onSkipFlacCompressionChange}
              ariaLabel={skipFlacCompression ? 'Skip FLAC compression enabled' : 'Skip FLAC compression disabled'}
            />
            <span className="text-sm font-medium text-foreground">
              Skip FLAC compression
            </span>
          </label>
          <p className="mt-1 text-sm text-muted-foreground">
            Uploads the preprocessed WAV instead of re-encoding to FLAC. API backend only; leave off for public endpoints with upload limits.
          </p>
        </div>

        <div className="pt-2 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={transcribeRawApiChunks}
              onChange={onTranscribeRawApiChunksChange}
              ariaLabel={transcribeRawApiChunks ? 'Send raw MP3 chunks enabled' : 'Send raw MP3 chunks disabled'}
            />
            <span className="text-sm font-medium text-foreground">
              Send raw MP3 chunks
            </span>
          </label>
          <p className="mt-1 text-sm text-muted-foreground">
            API backend and MP3 episodes only. Sends each chunk copied from the original, with no loudness
            filtering or re-encode. Saves CPU on small hosts; the server must handle quiet audio on its own.
          </p>
        </div>

        <div className="space-y-4 pt-2 border-t border-border">
          {whisperBackend !== WHISPER_BACKENDS.OPENAI_API && whisperBackend !== WHISPER_BACKENDS.MLX && (
            <div>
              <NumberRow
                id="gpuTranscribeMaxConcurrent"
                label="Concurrent GPU decodes"
                value={gpuTranscribeMaxConcurrent}
                limits={limits.gpuTranscribeMaxConcurrent}
                onCommit={onGpuTranscribeMaxConcurrentChange}
                helpId="gpuTranscribeMaxConcurrent-help"
              />
              <p id="gpuTranscribeMaxConcurrent-help" className="mt-1 text-sm text-muted-foreground">
                Local transcriptions allowed to decode on the GPU at once. Each one holds more GPU memory, so raise it only with memory to spare. Applies from the next transcription.
                {!gpuTranscribeMaxConcurrentApplies && ' This has no effect while transcription runs on the CPU.'}
              </p>
            </div>
          )}

          <div>
            <NumberRow
              id="parakeetCpuWorkers"
              label="Parallel decode workers"
              value={parakeetCpuWorkers}
              limits={limits.parakeetCpuWorkers}
              onCommit={onParakeetCpuWorkersChange}
              helpId="parakeetCpuWorkers-help"
            />
            <p id="parakeetCpuWorkers-help" className="mt-1 text-sm text-muted-foreground">
              Parakeet windows decoded at once on CPU. More workers are faster on multi-core hosts and use about 0.4 GB more RAM each. 1 decodes one window at a time.
              {!parakeetCpuWorkersApplies && (
                whisperBackend === WHISPER_BACKENDS.PARAKEET
                  ? ' This has no effect on a GPU, which always decodes one window at a time.'
                  : ' This has no effect unless the backend is Parakeet running on CPU.'
              )}
            </p>
          </div>

          {(whisperBackend === WHISPER_BACKENDS.LOCAL || whisperBackend === WHISPER_BACKENDS.PARAKEET
            || whisperBackend === WHISPER_BACKENDS.MLX) && (
            <div className="pt-2 border-t border-border">
              <label htmlFor="localModelIdleUnloadSeconds" className={labelBase}>
                Unload idle model after (seconds)
              </label>
              <NumberInput
                id="localModelIdleUnloadSeconds"
                value={localModelIdleUnloadSeconds}
                min={10}
                max={3600}
                fallback={1800}
                parse={(s) => parseInt(s, 10)}
                onCommit={onLocalModelIdleUnloadSecondsChange}
                ariaDescribedBy="localModelIdleUnloadSeconds-help"
              />
              <p id="localModelIdleUnloadSeconds-help" className="mt-1 text-sm text-muted-foreground">
                Frees GPU memory after this long without local transcription. The next one reloads the model, pausing that worker a few seconds. Default 1800.
              </p>
            </div>
          )}
        </div>

        <div className="space-y-4 pt-2 border-t border-border">
          <LlmGate disabled={!llmEnabled} id="global-verification">
            <label htmlFor="globalVerificationPass" className={labelBase}>
              Verification pass by default
            </label>
            <select
              id="globalVerificationPass"
              value={skipSecondPass ? 'skip' : 'run'}
              onChange={(e) => onSkipSecondPassChange(e.target.value === 'skip')}
              className={`w-full ${selectBase}`}
              aria-describedby="globalVerificationPass-help"
            >
              <option value="run">Run verification</option>
              <option value="skip">Skip verification</option>
            </select>
            <p id="globalVerificationPass-help" className="mt-2 text-sm text-muted-foreground">
              Re-transcribes the processed audio and scans it for missed ads. Feeds can override this.
            </p>
          </LlmGate>

          <div className="space-y-3">
            <NumberRow
              id="tailRetranscribeMinSeconds"
              label="Tail re-run minimum"
              value={tailRetranscribeMinSeconds}
              limits={limits.tailRetranscribeMinSeconds}
              onCommit={onTailRetranscribeMinSecondsChange}
              helpId="tailRetranscribe-help"
              unit="seconds"
            />
            <NumberRow
              id="tailRetranscribeMaxSeconds"
              label="Tail re-run maximum"
              value={tailRetranscribeMaxSeconds}
              limits={limits.tailRetranscribeMaxSeconds}
              onCommit={onTailRetranscribeMaxSecondsChange}
              helpId="tailRetranscribe-help"
              unit="seconds"
            />
            <p id="tailRetranscribe-help" className="text-sm text-muted-foreground">
              Re-transcribes an untranscribed tail in this range without voice-activity filtering, to catch quiet end ads. Minimum must not exceed maximum.
            </p>
          </div>
        </div>

        <p className="text-sm text-muted-foreground">
          A standby transcriber for when this one is down is set in{' '}
          <Link to="/settings#failover" className={`text-primary hover:underline ${focusRing}`}>Failover</Link>.
        </p>

        <div className="pt-2 border-t border-border space-y-3">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <label htmlFor="softTimeoutMinutes" className={`${labelBase} mb-0! w-36`}>
              Soft timeout
            </label>
            <NumberInput
              id="softTimeoutMinutes"
              value={softTimeoutMinutes}
              min={softMinMinutes}
              max={hardMaxMinutes}
              fallback={softMinMinutes}
              parse={(s) => parseInt(s, 10)}
              onCommit={onSoftTimeoutChange}
            />
            <span className="text-sm text-muted-foreground">minutes (default 60)</span>
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <label htmlFor="hardTimeoutMinutes" className={`${labelBase} mb-0! w-36`}>
              Hard timeout
            </label>
            <NumberInput
              id="hardTimeoutMinutes"
              value={hardTimeoutMinutes}
              min={softMinMinutes + 1}
              max={hardMaxMinutes}
              fallback={softMinMinutes + 1}
              parse={(s) => parseInt(s, 10)}
              onCommit={onHardTimeoutChange}
            />
            <span className="text-sm text-muted-foreground">minutes (default 120)</span>
          </div>
          <div className="flex items-center gap-3">
            <DemoDisabled>
              <button
                onClick={onTimeoutsSave}
                disabled={timeoutsSaveIsPending}
                className={`${btnLg} ${btnPrimary}`}
              >
                {timeoutsSaveIsPending ? 'Saving...' : 'Save timeouts'}
              </button>
            </DemoDisabled>
            {timeoutsSaveIsSuccess && !timeoutsError && <SavedBadge />}
            {timeoutsError && (
              <span className="text-sm text-destructive">{timeoutsError}</span>
            )}
          </div>
        </div>
      </div>
    </CollapsibleSection>
  );
}

function WhisperCapacityLine({ enabled, visible }: { enabled: boolean; visible: boolean }) {
  const { data } = useQuery({
    queryKey: ['whisperCapacity'],
    queryFn: getWhisperCapacity,
    enabled: enabled && visible,
    refetchInterval: 15000,
  });
  if (!enabled || !data) return null;
  const tone = data.exceedsCapacity ? 'text-warning' : 'text-muted-foreground';
  return (
    <>
      <p className={`text-xs ${tone}`}>
        Up to {data.worstCaseInFlight} requests in flight against a cap of {data.capacity}.
        {data.exceedsCapacity && ` The pool holds them to ${data.capacity}, so raise the cap or lower the dials.`}
        {data.leader && <> Currently {data.inFlight} in flight, {data.transcribingEpisodes} transcribing.</>}
      </p>
      <WhisperHealthLine health={data.health} configuredMaxRequests={data.capacity} />
    </>
  );
}

const MISMATCH_FIELD_LABELS: Record<string, string> = {
  compute_type: 'compute type',
  model: 'model',
  device: 'device',
};

function WhisperHealthLine({ health, configuredMaxRequests }: {
  health: WhisperHealthProbe | undefined;
  configuredMaxRequests: number;
}) {
  if (!health?.available) return null;
  if (health.mismatch && health.mismatch.length > 0) {
    const fields = health.mismatch.map((f) => MISMATCH_FIELD_LABELS[f] ?? f);
    return (
      <p className="text-xs text-warning">
        Instances disagree on {fields.join(', ')}.
      </p>
    );
  }
  const instances = health.instances ?? [];
  const count = instances.length;
  const model = instances[0]?.model ?? 'unknown';
  const suggested = health.suggested_max_requests ?? count;
  // Both numbers are hedged: the request total is summed over the same
  // undercounted instances, so it is equally a floor.
  const countLabel = `${count} ${count === 1 ? 'instance' : 'instances'}`;
  const hedge = health.sampled_floor ? 'at least ' : '';
  const lead = health.sampled_floor ? `At least ${countLabel}` : countLabel;
  return (
    <p className="text-xs text-muted-foreground">
      {lead} reporting {model}, {hedge}{suggested} requests total.
      {suggested !== configuredMaxRequests && ` Your cap is ${configuredMaxRequests}.`}
    </p>
  );
}

export default TranscriptionSection;
