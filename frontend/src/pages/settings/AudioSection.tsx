import CollapsibleSection from '../../components/CollapsibleSection';
import NumberInput from '../../components/NumberInput';
import ToggleSwitch from '../../components/ToggleSwitch';
import ReplacementAudioField from './ReplacementAudioField';
import { selectBase, labelBase, underToggle } from '../../components/fieldStyles';

interface AudioSectionProps {
  audioBitrate: string;
  onAudioBitrateChange: (bitrate: string) => void;
  audioEncoderCompressionLevel: string;
  onAudioEncoderCompressionLevelChange: (level: string) => void;
  audioReplacementSoundEnabled: boolean;
  onAudioReplacementSoundEnabledChange: (enabled: boolean) => void;
  audioMp3StreamCopyEnabled: boolean;
  onAudioMp3StreamCopyEnabledChange: (enabled: boolean) => void;
  audioNormalizeEnabled: boolean;
  onAudioNormalizeEnabledChange: (enabled: boolean) => void;
  audioNormalizeIntensity: string;
  onAudioNormalizeIntensityChange: (intensity: string) => void;
  maxAudioDownloadMb: number;
  onMaxAudioDownloadMbChange: (mb: number) => void;
  localUploadMaxMb: number;
  onLocalUploadMaxMbChange: (mb: number) => void;
}

function AudioSection({
  audioBitrate,
  onAudioBitrateChange,
  audioEncoderCompressionLevel,
  onAudioEncoderCompressionLevelChange,
  audioReplacementSoundEnabled,
  onAudioReplacementSoundEnabledChange,
  audioMp3StreamCopyEnabled,
  onAudioMp3StreamCopyEnabledChange,
  audioNormalizeEnabled,
  onAudioNormalizeEnabledChange,
  audioNormalizeIntensity,
  onAudioNormalizeIntensityChange,
  maxAudioDownloadMb,
  onMaxAudioDownloadMbChange,
  localUploadMaxMb,
  onLocalUploadMaxMbChange,
}: AudioSectionProps) {
  return (
    <CollapsibleSection title="Audio">
      <div className="space-y-4">
        <div>
          <label htmlFor="audioBitrate" className={labelBase}>
            Output bitrate
          </label>
          <select
            id="audioBitrate"
            value={audioBitrate}
            onChange={(e) => onAudioBitrateChange(e.target.value)}
            className={`w-full ${selectBase}`}
            aria-describedby="audioBitrate-help"
          >
            <option value="64k">64 kbps</option>
            <option value="96k">96 kbps</option>
            <option value="128k">128 kbps (recommended)</option>
            <option value="192k">192 kbps</option>
            <option value="256k">256 kbps</option>
          </select>
          <p id="audioBitrate-help" className="mt-1 text-sm text-muted-foreground">
            Applies when the episode is re-encoded.
          </p>
        </div>

        <div>
          <label htmlFor="audioEncoderCompressionLevel" className={labelBase}>
            Encoder compression level
          </label>
          <select
            id="audioEncoderCompressionLevel"
            value={audioEncoderCompressionLevel}
            onChange={(e) => onAudioEncoderCompressionLevelChange(e.target.value)}
            className={`w-full ${selectBase}`}
            aria-describedby="audioEncoderCompressionLevel-help"
          >
            <option value="default">Default</option>
            {Array.from({ length: 10 }, (_, i) => String(i)).map((level) => (
              <option key={level} value={level}>{level}</option>
            ))}
          </select>
          <p id="audioEncoderCompressionLevel-help" className="mt-1 text-sm text-muted-foreground">
            MP3 encoding quality: lower levels are slower with higher quality; higher levels encode faster. Default uses the encoder's own setting.
          </p>
        </div>

        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={audioMp3StreamCopyEnabled}
              onChange={onAudioMp3StreamCopyEnabledChange}
              ariaLabel="MP3 stream copy"
            />
            <span className="text-sm font-medium text-foreground">MP3 stream copy</span>
          </label>
          <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
            Tries compatible MP3 cuts; otherwise re-encodes.
          </p>
        </div>

        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={audioNormalizeEnabled}
              onChange={onAudioNormalizeEnabledChange}
              ariaLabel="Audio leveling"
            />
            <span className="text-sm font-medium text-foreground">Audio leveling (loudness normalization)</span>
          </label>
          <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
            Even out quiet and loud passages. A feed can override this on its Feed settings tab.
          </p>
        </div>

        {audioNormalizeEnabled && (
          <div>
            <label htmlFor="audioNormalizeIntensity" className={labelBase}>
              Normalization intensity
            </label>
            <select
              id="audioNormalizeIntensity"
              value={audioNormalizeIntensity}
              onChange={(e) => onAudioNormalizeIntensityChange(e.target.value)}
              className={`w-full ${selectBase}`}
              aria-describedby="audioNormalizeIntensity-help"
            >
              <option value="gentle">Gentle - Light leveling, preserves dynamics</option>
              <option value="normal">Normal - Balanced leveling (recommended)</option>
              <option value="aggressive">Aggressive - Strong leveling</option>
              <option value="extreme">Extreme - Heavy compression, very even level</option>
              <option value="maximum">Maximum - Flattest possible (may add slight pumping)</option>
            </select>
            <p id="audioNormalizeIntensity-help" className="mt-1 text-sm text-muted-foreground">
              Stronger settings flatten harder but reduce natural dynamics; Extreme and Maximum add compression on top.
            </p>
          </div>
        )}

        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={audioReplacementSoundEnabled}
              onChange={onAudioReplacementSoundEnabledChange}
              ariaLabel="Replacement sound"
            />
            <span className="text-sm font-medium text-foreground">Replacement sound</span>
          </label>
          <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
            Insert a sound where audio is removed.
          </p>
        </div>

        <ReplacementAudioField />

        <div className="pt-4 border-t border-border">
          <label htmlFor="maxAudioDownloadMb" className={labelBase}>
            Max episode download (MB)
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="maxAudioDownloadMb"
              value={maxAudioDownloadMb}
              min={1}
              max={1048576}
              fallback={500}
              parse={(s) => parseInt(s, 10)}
              onCommit={(mb) => {
                if (mb !== maxAudioDownloadMb) onMaxAudioDownloadMbChange(mb);
              }}
            />
            <span className="text-sm text-muted-foreground">MB (minimum 1)</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            Episode downloads over this size fail the episode instead of processing. Default 500 MB.
          </p>
        </div>

        <div className="pt-4 border-t border-border">
          <label htmlFor="localUploadMaxMb" className={labelBase}>
            Max upload size (MB)
          </label>
          <div className="flex items-center gap-3">
            <NumberInput
              id="localUploadMaxMb"
              value={localUploadMaxMb}
              min={1}
              max={4096}
              fallback={1024}
              parse={(s) => parseInt(s, 10)}
              onCommit={(mb) => {
                if (mb !== localUploadMaxMb) onLocalUploadMaxMbChange(mb);
              }}
            />
            <span className="text-sm text-muted-foreground">MB (minimum 1)</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            Largest file Add episode and Import accept. A reverse proxy or Cloudflare may cap uploads lower.
          </p>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default AudioSection;
