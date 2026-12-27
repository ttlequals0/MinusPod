import { useQuery } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import DraftNumberInput, { parseOptionalNumber } from '../../components/DraftNumberInput';
import ToggleSwitch from '../../components/ToggleSwitch';
import { invalidField, labelBase, selectBase, underToggle } from '../../components/fieldStyles';
import { getProcessingHistory } from '../../api/history';

// A failed stream stops early and says nothing about throughput.
const SPEED_OUTCOMES: readonly string[] = ['completed', 'waiting', 'abandoned'];

function useRecentStreamSpeed(enabled: boolean) {
  return useQuery({
    enabled: enabled === true,
    queryKey: ['streaming-run-speed'],
    queryFn: async () => {
      const data = await getProcessingHistory({ limit: 20 });
      const speeds = data.history
        .filter((row) => row.mode === 'stream' && row.streamSpeed != null
          && row.streamOutcome != null && SPEED_OUTCOMES.includes(row.streamOutcome))
        .slice(0, 5)
        .map((row) => row.streamSpeed as number);
      if (speeds.length === 0) return null;
      return speeds.reduce((a, b) => a + b, 0) / speeds.length;
    },
    staleTime: 60_000,
    retry: false,
  });
}

interface StreamingSettingsSectionProps {
  streamJitEnabled: boolean;
  onStreamJitEnabledChange: (enabled: boolean) => void;
  streamFollowupEnabled: boolean;
  onStreamFollowupEnabledChange: (enabled: boolean) => void;
  streamFirstChunkSeconds: number;
  onStreamFirstChunkSecondsChange: (seconds: number) => void;
  streamBitrate: string;
  onStreamBitrateChange: (bitrate: string) => void;
  streamChunkSeconds: number;
  onStreamChunkSecondsChange: (seconds: number) => void;
  streamSlots: number;
  onStreamSlotsChange: (slots: number) => void;
  streamHoldsPerWorker: number;
  onStreamHoldsPerWorkerChange: (holds: number) => void;
  episodeStreamPlayerEnabled: boolean;
  onEpisodeStreamPlayerEnabledChange: (enabled: boolean) => void;
}

const parseIntOrNull = (raw: string): number | null => {
  const n = parseOptionalNumber(raw);
  return n === null ? null : Math.trunc(n);
};

const dependentWrap = (jitEnabled: boolean) =>
  `transition-opacity ${jitEnabled ? '' : 'pointer-events-none opacity-50'}`;

function StreamingSettingsSection({
  streamJitEnabled,
  onStreamJitEnabledChange,
  streamFollowupEnabled,
  onStreamFollowupEnabledChange,
  streamFirstChunkSeconds,
  onStreamFirstChunkSecondsChange,
  streamBitrate,
  onStreamBitrateChange,
  streamChunkSeconds,
  onStreamChunkSecondsChange,
  streamSlots,
  onStreamSlotsChange,
  streamHoldsPerWorker,
  onStreamHoldsPerWorkerChange,
  episodeStreamPlayerEnabled,
  onEpisodeStreamPlayerEnabledChange,
}: StreamingSettingsSectionProps) {
  const recentSpeed = useRecentStreamSpeed(streamJitEnabled);
  const slotsInvalid = streamSlots < 0 || streamSlots > 8;
  const holdsInvalid = streamHoldsPerWorker < 1 || streamHoldsPerWorker > 64;
  const firstChunkInvalid = streamFirstChunkSeconds < 0 || streamFirstChunkSeconds > 600;
  const chunkInvalid = streamChunkSeconds < 60 || streamChunkSeconds > 600;

  return (
    <CollapsibleSection title="Streaming">
      <div className="space-y-4">
        {streamJitEnabled && recentSpeed.data != null && recentSpeed.data < 1 && (
          <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive-on-tint" role="alert">
            Recent streams ran at {recentSpeed.data.toFixed(2)}x playback speed, so listeners wait for
            audio. Use fewer concurrent streams or shorter chunks.
          </div>
        )}
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={streamJitEnabled}
              onChange={onStreamJitEnabledChange}
              ariaLabel="Stream unprocessed episodes"
            />
            <span className="text-sm font-medium text-foreground">
              Stream unprocessed episodes
            </span>
          </label>
          <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
            Plays unprocessed episodes while they process. Apps that auto-download keep the streamed preview.
          </p>
        </div>

        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={streamFollowupEnabled}
              onChange={onStreamFollowupEnabledChange}
              ariaLabel="Full process after a stream"
            />
            <span className="text-sm font-medium text-foreground">
              Full process after a stream
            </span>
          </label>
          <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
            Off keeps the streamed audio and skips the full run. A failed stream still gets one.
          </p>
        </div>

        <div>
          <label htmlFor="streamSlots" className={labelBase}>
            Concurrent streams
          </label>
          <DraftNumberInput
            id="streamSlots"
            min={0}
            max={8}
            step={1}
            value={streamSlots}
            fallback={streamSlots}
            parse={parseIntOrNull}
            onChange={(v) => { if (v !== null) onStreamSlotsChange(v); }}
            ariaDescribedBy="streamSlots-help"
            ariaInvalid={slotsInvalid}
            className={`w-24 ${invalidField}`}
          />
          <p id="streamSlots-help" className="mt-1 text-sm text-muted-foreground">
            0 turns streaming off.
          </p>
        </div>

        <div>
          <label htmlFor="streamHoldsPerWorker" className={labelBase}>
            Listeners per worker
          </label>
          <DraftNumberInput
            id="streamHoldsPerWorker"
            min={1}
            max={64}
            step={1}
            value={streamHoldsPerWorker}
            fallback={streamHoldsPerWorker}
            parse={parseIntOrNull}
            onChange={(v) => { if (v !== null) onStreamHoldsPerWorkerChange(v); }}
            ariaDescribedBy="streamHoldsPerWorker-help"
            ariaInvalid={holdsInvalid}
            className={`w-24 ${invalidField}`}
          />
          <p id="streamHoldsPerWorker-help" className="mt-1 text-sm text-muted-foreground">
            1 to 64. Default 4. Each listener holds one worker thread.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={episodeStreamPlayerEnabled}
              onChange={onEpisodeStreamPlayerEnabledChange}
              disabled={!streamJitEnabled}
              ariaLabel="Show the stream player on the episode page"
            />
            <span className="text-sm font-medium text-foreground">
              Show the stream player on the episode page
            </span>
          </label>
          <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
            Start and listen to a live stream from the episode page.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label htmlFor="streamFirstChunkSeconds" className={labelBase}>
            First chunk length (seconds)
          </label>
          <DraftNumberInput
            id="streamFirstChunkSeconds"
            min={0}
            max={600}
            step={1}
            value={streamFirstChunkSeconds}
            fallback={streamFirstChunkSeconds}
            disabled={!streamJitEnabled}
            parse={parseIntOrNull}
            onChange={(v) => { if (v !== null) onStreamFirstChunkSecondsChange(v); }}
            ariaDescribedBy="streamFirstChunkSeconds-help"
            ariaInvalid={firstChunkInvalid}
            className={`w-24 ${invalidField}`}
          />
          <p id="streamFirstChunkSeconds-help" className="mt-1 text-sm text-muted-foreground">
            0 uses the chunk length below. 15 to 20 starts audio sooner.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label htmlFor="streamBitrate" className={labelBase}>
            Stream bitrate
          </label>
          <select
            id="streamBitrate"
            value={streamBitrate}
            disabled={!streamJitEnabled}
            onChange={(e) => onStreamBitrateChange(e.target.value)}
            className={`w-full sm:w-56 ${selectBase}`}
            aria-describedby="streamBitrate-help"
          >
            <option value="auto">Match output setting</option>
            <option value="64k">64 kbps</option>
            <option value="96k">96 kbps</option>
            <option value="128k">128 kbps</option>
          </select>
          <p id="streamBitrate-help" className="mt-1 text-sm text-muted-foreground">
            The published episode uses the output bitrate in the Audio section.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label htmlFor="streamChunkSeconds" className={labelBase}>
            Chunk length (seconds)
          </label>
          <DraftNumberInput
            id="streamChunkSeconds"
            min={60}
            max={600}
            step={1}
            value={streamChunkSeconds}
            fallback={streamChunkSeconds}
            disabled={!streamJitEnabled}
            parse={parseIntOrNull}
            onChange={(v) => { if (v !== null) onStreamChunkSecondsChange(v); }}
            ariaDescribedBy="streamChunkSeconds-help"
            ariaInvalid={chunkInvalid}
            className={`w-24 ${invalidField}`}
          />
          <p id="streamChunkSeconds-help" className="mt-1 text-sm text-muted-foreground">
            60 to 600. Audio processed per chunk.
          </p>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default StreamingSettingsSection;
