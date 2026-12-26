import { useQuery } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import { selectBase, labelBase } from '../../components/fieldStyles';
import { getProcessingHistory } from '../../api/history';

// A failed stream stops early and says nothing about throughput.
const SPEED_OUTCOMES: readonly string[] = ['completed', 'waiting', 'abandoned'];

function useRecentStreamSpeed() {
  return useQuery({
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
  streamFirstChunkSeconds: number;
  onStreamFirstChunkSecondsChange: (seconds: number) => void;
  streamBitrate: string;
  onStreamBitrateChange: (bitrate: string) => void;
  streamChunkSeconds: number;
  onStreamChunkSecondsChange: (seconds: number) => void;
  streamSlots: number;
  onStreamSlotsChange: (slots: number) => void;
  episodeStreamPlayerEnabled: boolean;
  onEpisodeStreamPlayerEnabledChange: (enabled: boolean) => void;
}

const dependentWrap = (jitEnabled: boolean) =>
  `transition-opacity ${jitEnabled ? '' : 'pointer-events-none opacity-50'}`;

function StreamingSettingsSection({
  streamJitEnabled,
  onStreamJitEnabledChange,
  streamFirstChunkSeconds,
  onStreamFirstChunkSecondsChange,
  streamBitrate,
  onStreamBitrateChange,
  streamChunkSeconds,
  onStreamChunkSecondsChange,
  streamSlots,
  onStreamSlotsChange,
  episodeStreamPlayerEnabled,
  onEpisodeStreamPlayerEnabledChange,
}: StreamingSettingsSectionProps) {
  const recentSpeed = useRecentStreamSpeed();

  return (
    <CollapsibleSection title="Streaming">
      <div className="space-y-4">
        {streamJitEnabled && recentSpeed.data != null && recentSpeed.data < 1 && (
          <p className="text-sm text-destructive" role="status">
            Recent streams ran at {recentSpeed.data.toFixed(2)}x playback speed, so listeners wait for
            audio. Use fewer concurrent streams or shorter chunks.
          </p>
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
          <p className="mt-2 text-sm text-muted-foreground">
            Plays an unprocessed episode while it processes. A normal run then publishes the final file.
            Apps that download in the background keep the streamed preview. For shows you play on demand,
            turn streaming on per feed.
          </p>
        </div>

        <div>
          <label htmlFor="streamSlots" className={labelBase}>
            Concurrent streams
          </label>
          <input
            id="streamSlots"
            type="number"
            min={0}
            max={8}
            value={streamSlots}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              if (!Number.isNaN(parsed)) onStreamSlotsChange(parsed);
            }}
            className={`w-full ${selectBase}`}
            aria-describedby="streamSlots-help"
          />
          <p id="streamSlots-help" className="mt-1 text-sm text-muted-foreground">
            Episodes that can stream at once. 0 turns streaming off.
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
          <p className="mt-2 text-sm text-muted-foreground">
            Shown while the episode processes.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label htmlFor="streamFirstChunkSeconds" className={labelBase}>
            First chunk length (seconds)
          </label>
          <input
            id="streamFirstChunkSeconds"
            type="number"
            min={0}
            max={600}
            value={streamFirstChunkSeconds}
            disabled={!streamJitEnabled}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              if (!Number.isNaN(parsed)) onStreamFirstChunkSecondsChange(parsed);
            }}
            className={`w-full ${selectBase}`}
            aria-describedby="streamFirstChunkSeconds-help"
          />
          <p id="streamFirstChunkSeconds-help" className="mt-1 text-sm text-muted-foreground">
            0 uses the chunk length below. A shorter first chunk, such as 15 to 20, starts audio sooner.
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
            className={`w-full ${selectBase}`}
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
          <input
            id="streamChunkSeconds"
            type="number"
            min={60}
            max={600}
            value={streamChunkSeconds}
            disabled={!streamJitEnabled}
            onChange={(e) => {
              const parsed = parseInt(e.target.value, 10);
              if (!Number.isNaN(parsed)) onStreamChunkSecondsChange(parsed);
            }}
            className={`w-full ${selectBase}`}
            aria-describedby="streamChunkSeconds-help"
          />
          <p id="streamChunkSeconds-help" className="mt-1 text-sm text-muted-foreground">
            60 to 600. Audio processed before each new chunk plays.
          </p>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default StreamingSettingsSection;
