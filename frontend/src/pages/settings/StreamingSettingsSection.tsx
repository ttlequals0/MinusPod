import { useQuery } from '@tanstack/react-query';
import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import { selectBase, labelBase } from '../../components/fieldStyles';
import { getProcessingHistory } from '../../api/history';

function useRecentStreamSpeed() {
  return useQuery({
    queryKey: ['streaming-run-speed'],
    queryFn: async () => {
      const data = await getProcessingHistory({ limit: 20 });
      const speeds = data.history
        .filter((row) => row.mode === 'stream' && row.streamSpeed != null)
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
  episodeStreamPlayerEnabled,
  onEpisodeStreamPlayerEnabledChange,
}: StreamingSettingsSectionProps) {
  const recentSpeed = useRecentStreamSpeed();

  return (
    <CollapsibleSection title="Streaming">
      <div className="space-y-4">
        {streamJitEnabled && recentSpeed.data != null && recentSpeed.data < 1 && (
          <p className="text-sm text-destructive" role="status">
            Recent streams ran at {recentSpeed.data.toFixed(2)}x playback: listeners wait for
            chunks at this speed. Fewer concurrent streams or a smaller chunk length helps.
          </p>
        )}
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={streamJitEnabled}
              onChange={onStreamJitEnabledChange}
              ariaLabel="Stream JIT enabled"
            />
            <span className="text-sm font-medium text-foreground">
              Stream JIT (play unprocessed episodes immediately)
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            When a player requests an unprocessed episode, hold the connection and stream
            ad-cut audio while the episode processes; the streamed cut is published as
            the episode's processed audio when the run finishes. Live runs are listed on
            the Queue page under Streaming.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={episodeStreamPlayerEnabled}
              onChange={onEpisodeStreamPlayerEnabledChange}
              disabled={!streamJitEnabled}
              ariaLabel="Show stream player in episode page"
            />
            <span className="text-sm font-medium text-foreground">
              Show stream player in episode page
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            While an episode is still processing, show the normal player fed by the live
            cut. Ads removed, processed length, and total length fill in as the run
            acquires them.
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
            0 uses the Streaming chunk length below. A shorter first chunk (e.g. 15-20) delivers the
            first audio sooner.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label htmlFor="streamBitrate" className={labelBase}>
            Streaming preview bitrate
          </label>
          <select
            id="streamBitrate"
            value={streamBitrate}
            disabled={!streamJitEnabled}
            onChange={(e) => onStreamBitrateChange(e.target.value)}
            className={`w-full ${selectBase}`}
            aria-describedby="streamBitrate-help"
          >
            <option value="64k">64 kbps</option>
            <option value="96k">96 kbps</option>
            <option value="128k">128 kbps</option>
          </select>
          <p id="streamBitrate-help" className="mt-1 text-sm text-muted-foreground">
            Applies to live streamed previews (mono). The published episode uses the output
            bitrate in the Audio section.
          </p>
        </div>

        <div className={dependentWrap(streamJitEnabled)} aria-disabled={!streamJitEnabled}>
          <label htmlFor="streamChunkSeconds" className={labelBase}>
            Streaming chunk length (seconds)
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
            How much audio the streaming pipeline processes before the next cut lands (60-600).
          </p>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default StreamingSettingsSection;
