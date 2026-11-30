import type { ReactNode } from 'react';
import { SEGMENT_ACTIONS, SEGMENT_ACTION_LABELS, type SegmentAction } from '../utils/segmentCategory';
import SegmentedToggle from './SegmentedToggle';

// Extra first option for per-feed rows: "no override, follow the global action".
interface InheritOption {
  label: ReactNode;
  // Accessible name; should include the resolved global action.
  ariaLabel: string;
}

type SegmentActionToggleProps = {
  ariaLabel: string;
  disabled?: boolean;
} & (
  | { inherit?: undefined; value: SegmentAction; onChange: (action: SegmentAction) => void }
  | { inherit: InheritOption; value: SegmentAction | 'inherit'; onChange: (action: SegmentAction | 'inherit') => void }
);

type Choice = SegmentAction | 'inherit';

const ACTION_OPTIONS: { value: Choice; label: ReactNode }[] = SEGMENT_ACTIONS.map((action) => ({
  value: action,
  label: SEGMENT_ACTION_LABELS[action],
}));

// Remove/beep/keep/mark control shared by the global and per-feed
// segment-action matrices. The per-feed one adds Inherit as the first option.
function SegmentActionToggle(props: SegmentActionToggleProps) {
  const { ariaLabel, disabled, inherit } = props;
  const options = inherit
    ? [{ value: 'inherit' as Choice, label: inherit.label, ariaLabel: inherit.ariaLabel }, ...ACTION_OPTIONS]
    : ACTION_OPTIONS;
  return (
    <SegmentedToggle<Choice>
      options={options}
      value={props.value}
      onChange={props.onChange as (value: Choice) => void}
      ariaLabel={ariaLabel}
      disabled={disabled}
      mobileTouchTarget
      fillOnPhone={!!inherit}
    />
  );
}

export default SegmentActionToggle;
