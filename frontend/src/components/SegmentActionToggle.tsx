import type { ReactNode } from 'react';
import { SEGMENT_ACTIONS, SEGMENT_ACTION_LABELS, type SegmentAction } from '../utils/segmentCategory';
import SegmentedToggle from './SegmentedToggle';

// Extra first option for per-feed rows: "no override, follow the global action".
export interface InheritOption {
  label: ReactNode;
  // Accessible name; should include the resolved global action.
  ariaLabel: string;
}

type SegmentActionToggleProps<A extends string> = {
  ariaLabel: string;
  disabled?: boolean;
  // Defaults to remove/beep/keep/mark; pass all three to use another action set.
  actions?: A[];
  labels?: Record<A, ReactNode>;
  // Per-action accessible names where the visible label is not enough.
  ariaLabels?: Partial<Record<A, string>>;
  // Phone layout: with Inherit the options form a grid and without it they fill the row.
  inheritGrid?: boolean;
} & (
  | { inherit?: undefined; value: A; onChange: (action: A) => void }
  | { inherit: InheritOption; value: A | 'inherit'; onChange: (action: A | 'inherit') => void }
);

// Segment action control shared by the global and per-feed matrices. The per-feed one adds Inherit first.
function SegmentActionToggle<A extends string = SegmentAction>(props: SegmentActionToggleProps<A>) {
  const { ariaLabel, disabled, inherit, inheritGrid, ariaLabels } = props;
  const actions = props.actions ?? (SEGMENT_ACTIONS as string[] as A[]);
  const labels = props.labels ?? (SEGMENT_ACTION_LABELS as Record<string, ReactNode> as Record<A, ReactNode>);
  const actionOptions: { value: A | 'inherit'; label: ReactNode; ariaLabel?: string }[] = actions.map((action) => ({
    value: action,
    label: labels[action],
    ariaLabel: ariaLabels?.[action],
  }));
  const options = inherit
    ? [{ value: 'inherit' as const, label: inherit.label, ariaLabel: inherit.ariaLabel }, ...actionOptions]
    : actionOptions;
  return (
    <SegmentedToggle<A | 'inherit'>
      options={options}
      value={props.value}
      onChange={props.onChange as (value: A | 'inherit') => void}
      ariaLabel={ariaLabel}
      disabled={disabled}
      mobileTouchTarget
      fillOnPhone={inheritGrid ? !inherit : !!inherit}
      gridOnPhone={!!inheritGrid && !!inherit}
    />
  );
}

export default SegmentActionToggle;
