import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import SavedBadge from './SavedBadge';
import DraftNumberInput from '../../components/DraftNumberInput';
import { btnLg, btnPrimary } from '../../components/buttonStyles';
import { DemoDisabled } from '../../components/DemoDisabled';

interface StorageRetentionSectionProps {
  keepOriginalAudio: boolean;
  onKeepOriginalAudioChange: (enabled: boolean) => void;
  keepOriginalSaveIsPending: boolean;
  retentionEnabled: boolean;
  retentionDays: number;
  onRetentionEnabledChange: (enabled: boolean) => void;
  onRetentionDaysChange: (days: number) => void;
  originalRetentionDays: number;
  onOriginalRetentionDaysChange: (days: number) => void;
  unfetchedRetentionDays: number;
  onUnfetchedRetentionDaysChange: (days: number) => void;
  fetchedRetentionGraceDays: number;
  onFetchedRetentionGraceDaysChange: (days: number) => void;
  onSave: () => void;
  saveIsPending: boolean;
  saveIsSuccess: boolean;
  saveError?: string | null;
}

function StorageRetentionSection({
  keepOriginalAudio,
  onKeepOriginalAudioChange,
  keepOriginalSaveIsPending,
  retentionEnabled,
  retentionDays,
  onRetentionEnabledChange,
  onRetentionDaysChange,
  originalRetentionDays,
  onOriginalRetentionDaysChange,
  unfetchedRetentionDays,
  onUnfetchedRetentionDaysChange,
  fetchedRetentionGraceDays,
  onFetchedRetentionGraceDaysChange,
  onSave,
  saveIsPending,
  saveIsSuccess,
  saveError,
}: StorageRetentionSectionProps) {
  const originalControlsActive = keepOriginalAudio && retentionEnabled;
  const originalExceedsProcessed =
    originalControlsActive && originalRetentionDays > retentionDays;

  const handleOriginalBlur = () => {
    if (originalRetentionDays > retentionDays) {
      onOriginalRetentionDaysChange(retentionDays);
    }
  };

  return (
    <CollapsibleSection title="Storage and retention" storageKey="settings-section-storage-&-retention">
      <div className="space-y-4">
        <div>
          <div className="flex items-center gap-3 mb-3">
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={retentionEnabled}
                onChange={onRetentionEnabledChange}
                ariaLabel={retentionEnabled ? 'Retention enabled' : 'Retention disabled'}
              />
              <span className="text-sm font-medium text-foreground">
                {retentionEnabled ? 'Retention enabled' : 'Retention disabled'}
              </span>
            </label>
          </div>
          <div className="flex items-center gap-3">
            <label htmlFor="retentionDays" className="text-sm text-muted-foreground whitespace-nowrap">
              Retain processed files for
            </label>
            <DraftNumberInput
              id="retentionDays"
              value={retentionEnabled ? retentionDays : null}
              fallback={null}
              onChange={(v) => onRetentionDaysChange(v ?? 0)}
              parse={(raw) => (raw === '' ? null : parseInt(raw, 10) || 0)}
              disabled={!retentionEnabled}
              min={1}
              max={3650}
              step={1}
              placeholder="30"
              className="w-24"
            />
            <span className="text-sm text-muted-foreground">days</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            Processed audio files older than this are deleted and episodes reset to Discovered. Episode records and processing history are always kept.
          </p>
        </div>

        <div className="pt-4 border-t border-border">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <label htmlFor="unfetchedRetentionDays" className="text-sm text-muted-foreground whitespace-nowrap">
              Keep never-downloaded episodes for
            </label>
            <DraftNumberInput
              id="unfetchedRetentionDays"
              value={retentionEnabled ? unfetchedRetentionDays : null}
              fallback={null}
              onChange={(v) => onUnfetchedRetentionDaysChange(v ?? 0)}
              parse={(raw) => (raw === '' ? null : parseInt(raw, 10) || 0)}
              disabled={!retentionEnabled}
              min={0}
              max={3650}
              step={1}
              placeholder="0"
              className="w-24"
            />
            <span className="text-sm text-muted-foreground">days, 0 to turn off</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            Keeps processed episodes no app has downloaded yet, in case the app is offline. Applies only when longer than the retention above.
          </p>

          <div className="mt-4 flex flex-wrap items-center gap-x-3 gap-y-1">
            <label htmlFor="fetchedRetentionGraceDays" className="text-sm text-muted-foreground whitespace-nowrap">
              Keep after first download for
            </label>
            <DraftNumberInput
              id="fetchedRetentionGraceDays"
              value={retentionEnabled && unfetchedRetentionDays > 0 ? fetchedRetentionGraceDays : null}
              fallback={null}
              onChange={(v) => onFetchedRetentionGraceDaysChange(v ?? 0)}
              parse={(raw) => (raw === '' ? null : parseInt(raw, 10) || 0)}
              disabled={!retentionEnabled || unfetchedRetentionDays <= 0}
              min={0}
              max={365}
              step={1}
              placeholder="3"
              className="w-24"
            />
            <span className="text-sm text-muted-foreground">days</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            After the first download, keep the episode at least this long so a failed download can be retried. Saved with the button below.
          </p>
        </div>

        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={keepOriginalAudio}
              onChange={onKeepOriginalAudioChange}
              disabled={keepOriginalSaveIsPending}
              ariaLabel="Keep original audio after processing"
            />
            <span className="text-sm font-medium text-foreground">
              Keep original audio after processing
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Keep pre-cut audio for the ad editor, audio cues and reprocessing. Roughly doubles audio storage. Applies to newly processed episodes.
          </p>

          <div className="mt-4 flex items-center gap-3">
            <label htmlFor="originalRetentionDays" className="text-sm text-muted-foreground whitespace-nowrap">
              Retain original audio for
            </label>
            <DraftNumberInput
              id="originalRetentionDays"
              value={originalControlsActive ? originalRetentionDays : null}
              fallback={null}
              onChange={(v) => onOriginalRetentionDaysChange(v ?? 0)}
              parse={(raw) => (raw === '' ? null : parseInt(raw, 10) || 0)}
              onBlur={handleOriginalBlur}
              disabled={!originalControlsActive}
              min={1}
              step={1}
              max={retentionEnabled ? retentionDays : 3650}
              placeholder={String(retentionDays)}
              ariaInvalid={originalExceedsProcessed}
              className="w-24"
            />
            <span className="text-sm text-muted-foreground">days</span>
          </div>
          <p className="mt-2 text-sm text-muted-foreground">
            Drop the original copy sooner than the processed file. Capped at the processed retention ({retentionDays} {retentionDays === 1 ? 'day' : 'days'}). Saved with the button below.
          </p>
          {originalExceedsProcessed && (
            <p className="mt-1 text-sm text-destructive">
              Cannot exceed processed retention ({retentionDays} {retentionDays === 1 ? 'day' : 'days'}). Clamped on save.
            </p>
          )}
        </div>

        <div className="pt-2">
          <DemoDisabled>
            <button
              type="button"
              onClick={onSave}
              disabled={saveIsPending || originalExceedsProcessed}
              className={`${btnLg} ${btnPrimary}`}
            >
              {saveIsPending ? 'Saving...' : 'Save retention settings'}
            </button>
          </DemoDisabled>
          {saveIsSuccess && <SavedBadge className="ml-3" />}
          {saveError && (
            <p role="alert" className="mt-2 text-sm text-destructive">{saveError}</p>
          )}
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default StorageRetentionSection;
