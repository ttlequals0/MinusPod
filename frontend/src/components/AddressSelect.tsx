import { labelBase, selectBase } from './fieldStyles';

export type AddressChoice = 'local' | 'remote';

interface Props {
  id: string;
  label: string;
  value: AddressChoice;
  onChange: (value: AddressChoice) => void;
  className?: string;
}

// Local or remote (Culvert) feed addresses; callers show it only while Culvert is active.
function AddressSelect({ id, label, value, onChange, className = 'w-full' }: Props) {
  return (
    <>
      <label htmlFor={id} className={labelBase}>{label}</label>
      <select id={id} className={`${selectBase} ${className}`} value={value} onChange={(e) => onChange(e.target.value as AddressChoice)}>
        <option value="local">Local addresses</option>
        <option value="remote">Remote addresses (Culvert)</option>
      </select>
    </>
  );
}

export default AddressSelect;
