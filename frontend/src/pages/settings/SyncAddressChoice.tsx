import { useId } from 'react';
import type { SyncAddress } from '../../api/gpodder';
import { selectBase, labelBase } from '../../components/fieldStyles';
import { subHeading } from '../../components/pageStyles';
import { useCulvertSettings } from '../../hooks/useCulvertSettings';
import { callout } from './syncFormParts';

interface Props {
  target: string;
  value: SyncAddress | undefined;
  onChange: (value: SyncAddress) => void;
  warning: 'culvert_inactive' | null | undefined;
}

// Which feed addresses a sync target receives; the remote choice is offered only while Culvert is active.
function SyncAddressChoice({ target, value = 'local', onChange, warning }: Props) {
  const id = useId();
  const { data } = useCulvertSettings();
  const active = data?.active === true;
  // A target already set to remote keeps showing the choice while Culvert is off, so the warning has its control.
  if (!active && value !== 'remote') return null;
  return (
    <div className="pt-3 border-t border-border space-y-2">
      <h4 className={subHeading}>Feed addresses</h4>
      <div>
        <label htmlFor={id} className={labelBase}>Addresses to send to {target}</label>
        <select id={id} className={`${selectBase} w-full max-w-md`} value={value} onChange={(e) => onChange(e.target.value as SyncAddress)}>
          <option value="local">Local addresses</option>
          <option value="remote" disabled={!active && value !== 'remote'}>Remote addresses (Culvert)</option>
        </select>
      </div>
      {warning === 'culvert_inactive' && (
        <p role="alert" className={callout}>
          Culvert is off or has no usable address, so nothing new is sent and nothing is removed. Turn Culvert on, or choose local addresses.
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        Remote addresses work from anywhere. Changing this updates the feeds on {target} at the next sync.
      </p>
    </div>
  );
}

export default SyncAddressChoice;
