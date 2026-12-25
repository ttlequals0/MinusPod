import CollapsibleSection from '../../components/CollapsibleSection';
import ToggleSwitch from '../../components/ToggleSwitch';
import SegmentActionToggle from '../../components/SegmentActionToggle';
import { subHeading } from '../../components/pageStyles';
import {
  SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS, SEGMENT_CATEGORY_DESCRIPTIONS, DEFAULT_SEGMENT_ACTION, SEGMENT_ROW_GRID,
  SEGMENT_OVERRIDE_KEYS, SEGMENT_OVERRIDE_LABELS, SEGMENT_OVERRIDE_DESCRIPTIONS, DEFAULT_SEGMENT_OVERRIDE_ACTIONS,
  SEGMENT_OVERRIDE_ACTIONS, SEGMENT_OVERRIDE_ACTION_LABELS, SEGMENT_OVERRIDE_ACTION_ARIA_LABELS,
  type SegmentCategory, type SegmentAction, type SegmentOverrideKey, type SegmentOverrideAction,
} from '../../utils/segmentCategory';

interface SegmentActionsSectionProps {
  segmentCategoryActions: Partial<Record<SegmentCategory, SegmentAction>>;
  onSegmentCategoryActionChange: (category: SegmentCategory, action: SegmentAction) => void;
  /** Global override rows for markers whose category is set to Keep or Mark. */
  segmentOverrideActions: Partial<Record<SegmentOverrideKey, SegmentOverrideAction>>;
  /** Called with one changed override row. */
  onSegmentOverrideActionChange: (key: SegmentOverrideKey, action: SegmentOverrideAction) => void;
  detectShowSegments: boolean;
  onDetectShowSegmentsChange: (enabled: boolean) => void;
  snipShortAsks: boolean;
  onSnipShortAsksChange: (enabled: boolean) => void;
}

function SegmentActionsSection({
  segmentCategoryActions,
  onSegmentCategoryActionChange,
  segmentOverrideActions,
  onSegmentOverrideActionChange,
  detectShowSegments,
  onDetectShowSegmentsChange,
  snipShortAsks,
  onSnipShortAsksChange,
}: SegmentActionsSectionProps) {
  return (
    <CollapsibleSection
      title="Segment actions"
      subtitle="What happens to each kind of detected segment, and whether to look for show-structure segments at all."
      storageKey="settings-section-segment-actions"
      anchorId="segment-actions"
    >
      <div className="space-y-6">
        <div>
          <p className="text-sm text-muted-foreground">
            Remove cuts a segment, Beep replaces it with a tone, Keep leaves it, Mark leaves it and adds a skippable chapter.
          </p>
          <div className="mt-3 space-y-2">
            {SEGMENT_CATEGORIES.map((category) => (
              <div key={category} className={SEGMENT_ROW_GRID}>
                <div className="min-w-0">
                  <span className="text-sm text-foreground block">{SEGMENT_CATEGORY_LABELS[category]}</span>
                  <span className="text-xs text-muted-foreground block">{SEGMENT_CATEGORY_DESCRIPTIONS[category]}</span>
                </div>
                <SegmentActionToggle
                  value={segmentCategoryActions[category] ?? DEFAULT_SEGMENT_ACTION}
                  onChange={(action) => onSegmentCategoryActionChange(category, action)}
                  ariaLabel={`${SEGMENT_CATEGORY_LABELS[category]} action`}
                />
              </div>
            ))}
          </div>
        </div>

        <div className="pt-4 border-t border-border">
          <h4 className={subHeading}>Overrides</h4>
          <p className="mt-1 text-sm text-muted-foreground">
            Apply only when a segment's category is set to Keep or Mark. Category leaves the category's action.
          </p>
          <div className="mt-3 space-y-2">
            {SEGMENT_OVERRIDE_KEYS.map((key) => (
              <div key={key} className={SEGMENT_ROW_GRID}>
                <div className="min-w-0">
                  <span className="text-sm text-foreground block">{SEGMENT_OVERRIDE_LABELS[key]}</span>
                  <span className="text-xs text-muted-foreground block">{SEGMENT_OVERRIDE_DESCRIPTIONS[key]}</span>
                </div>
                <SegmentActionToggle
                  actions={SEGMENT_OVERRIDE_ACTIONS}
                  labels={SEGMENT_OVERRIDE_ACTION_LABELS}
                  ariaLabels={SEGMENT_OVERRIDE_ACTION_ARIA_LABELS}
                  inheritGrid
                  value={segmentOverrideActions[key] ?? DEFAULT_SEGMENT_OVERRIDE_ACTIONS[key]}
                  onChange={(action) => onSegmentOverrideActionChange(key, action)}
                  ariaLabel={`${SEGMENT_OVERRIDE_LABELS[key]} action`}
                />
              </div>
            ))}
          </div>
        </div>

        {/* Global default for show-segment (intro/outro/housekeeping) detection. */}
        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={detectShowSegments}
              onChange={onDetectShowSegmentsChange}
              ariaLabel="Detect intro, outro, and housekeeping segments"
            />
            <span className="text-sm font-medium text-foreground">
              Detect intro, outro, and housekeeping segments
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Applies to feeds that have not set their own value.
          </p>
        </div>

        <div className="pt-4 border-t border-border">
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={snipShortAsks}
              onChange={onSnipShortAsksChange}
              ariaLabel="Detect short host asks and sponsor thanks"
            />
            <span className="text-sm font-medium text-foreground">
              Detect short host asks and sponsor thanks
            </span>
          </label>
          <p className="mt-2 text-sm text-muted-foreground">
            Finds short host asks (subscribe, rate, own promotion, sponsor thank-yous; 2-40 s). Each follows its category's action.
            Applies to feeds that have not set their own value.
          </p>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default SegmentActionsSection;
