import type { ReactNode } from 'react';
import {
  SEGMENT_OVERRIDE_ACTIONS, SEGMENT_OVERRIDE_ACTION_LABELS, type SegmentOverrideAction,
} from '../utils/segmentCategory';
import SegmentedToggle from './SegmentedToggle';

interface InheritOption {
  /** Visible label of the first, inherit segment. */
  label: ReactNode;
  /** Accessible name; should include the resolved global choice. */
  ariaLabel: string;
}

type SegmentOverrideToggleProps = {
  /** Accessible name of the radio group. */
  ariaLabel: string;
  /** Dims the group and ignores input. */
  disabled?: boolean;
} & (
  | { inherit?: undefined; value: SegmentOverrideAction; onChange: (action: SegmentOverrideAction) => void }
  | {
    inherit: InheritOption;
    value: SegmentOverrideAction | 'inherit';
    onChange: (action: SegmentOverrideAction | 'inherit') => void;
  }
);

type Choice = SegmentOverrideAction | 'inherit';

const OPTIONS: { value: Choice; label: ReactNode; ariaLabel?: string }[] = SEGMENT_OVERRIDE_ACTIONS.map((action) => ({
  value: action,
  label: SEGMENT_OVERRIDE_ACTION_LABELS[action],
  ariaLabel: action === 'category' ? 'Use category action' : undefined,
}));

/**
 * Category/remove/beep/mark/keep control for the segment action override rows, global and per feed.
 * The per-feed one adds Inherit as the first option, and its six choices form a 3x2 grid on a phone;
 * the global one's five fill the row there.
 */
const SegmentOverrideToggle = (props: SegmentOverrideToggleProps) => {
  const { ariaLabel, disabled, inherit } = props;
  const options = inherit
    ? [{ value: 'inherit' as Choice, label: inherit.label, ariaLabel: inherit.ariaLabel }, ...OPTIONS]
    : OPTIONS;
  return (
    <SegmentedToggle<Choice>
      options={options}
      value={props.value}
      onChange={props.onChange as (value: Choice) => void}
      ariaLabel={ariaLabel}
      disabled={disabled}
      mobileTouchTarget
      fillOnPhone={!inherit}
      gridOnPhone={!!inherit}
    />
  );
};

export default SegmentOverrideToggle;
