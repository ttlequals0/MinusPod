import { WHISPER_BACKENDS } from '../../api/types';

export interface BackendAvailability {
  local: boolean;
  parakeet: boolean;
  mlx: boolean;
}

export const ALL_BACKENDS_AVAILABLE: BackendAvailability = { local: true, parakeet: true, mlx: true };

// An older server omits the fields, so a missing one reads as installed.
export function backendAvailability(settings?: {
  whisperLocalAvailable?: boolean;
  whisperParakeetAvailable?: boolean;
  whisperMlxAvailable?: boolean;
} | null): BackendAvailability {
  return {
    local: settings?.whisperLocalAvailable ?? ALL_BACKENDS_AVAILABLE.local,
    parakeet: settings?.whisperParakeetAvailable ?? ALL_BACKENDS_AVAILABLE.parakeet,
    mlx: settings?.whisperMlxAvailable ?? ALL_BACKENDS_AVAILABLE.mlx,
  };
}

function option(value: string, label: string, available: boolean) {
  return (
    <option value={value} disabled={!available}>
      {available ? label : `${label} - not installed`}
    </option>
  );
}

export function WhisperBackendOptions({ availability }: { availability: BackendAvailability }) {
  return (
    <>
      {option(WHISPER_BACKENDS.LOCAL, 'Local (faster-whisper)', availability.local)}
      {option(WHISPER_BACKENDS.PARAKEET, 'Local (Parakeet TDT 0.6B v3)', availability.parakeet)}
      {option(WHISPER_BACKENDS.MLX, 'Local (MLX Whisper, Apple GPU)', availability.mlx)}
      <option value={WHISPER_BACKENDS.OPENAI_API}>Remote API (OpenAI-compatible)</option>
    </>
  );
}

export function backendAvailabilityHelp(availability: BackendAvailability): string | null {
  const missing = [
    !availability.local && 'faster-whisper',
    !availability.parakeet && 'Parakeet',
    !availability.mlx && 'MLX Whisper (Apple silicon Macs only)',
  ].filter(Boolean);
  if (missing.length === 0) return null;
  if (missing.length === 3) return 'This install has no local transcription packages, so only the remote API can be selected.';
  return `This install does not include ${missing.join(' or ')}, so it cannot be selected.`;
}
