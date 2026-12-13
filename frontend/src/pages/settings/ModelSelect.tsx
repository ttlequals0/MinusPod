import { useState } from 'react';
import type { ReactNode } from 'react';
import type { ClaudeModel } from '../../api/types';
import type { ModelCatalog } from '../../hooks/useModelCatalog';
import CatalogStatus from '../../components/CatalogStatus';
import { formatModelLabel } from './settingsUtils';
import { btnBase, btnGhost } from '../../components/buttonStyles';
import { inputBase, selectBase, labelBase } from '../../components/fieldStyles';
import { useGroupDisabled } from '../../components/DisabledGroup';

interface ModelSelectProps {
  id: string;
  label: string;
  value: string;
  catalog: ModelCatalog;
  onChange: (model: string) => void;
  description?: ReactNode;
  // Labels the blank value when blank means "inherit" rather than unset.
  inheritLabel?: string;
  inheritValue?: string;
  // Spans three rows of a grid parent so label row, control and notes line up with a sibling.
  aligned?: boolean;
  // Greys the select and free-text field; the value is kept.
  disabled?: boolean;
}

// A saved model id the catalog does not list, or no catalog at all, would
// render the <select> blank, which users read as "the setting was reset".
function renderOrphan(value: string, models: ClaudeModel[] | undefined) {
  if (!value) return null;
  if (!models) return <option value={value}>{value}</option>;
  if (models.some((m) => m.id === value)) return null;
  return <option value={value}>{value} (current, not in catalog)</option>;
}

function ModelSelect({
  id, label, value, catalog, onChange, description, inheritLabel, inheritValue = '', aligned, disabled,
}: ModelSelectProps) {
  // Free-text toggle lets proxies, private deployments and new model ids in
  // despite the catalog only listing what the provider advertises.
  const [typed, setTyped] = useState(false);
  // A disabled group (LLM provider None) is not editable, so a blank model is not an error there.
  const groupDisabled = useGroupDisabled() || Boolean(disabled);
  const unset = !value && (!inheritLabel || inheritValue !== '');
  const notConfigured = unset && !groupDisabled;
  const requiredMessageId = `${id}-required-message`;
  return (
    <div className={aligned ? 'grid grid-rows-subgrid row-span-3 gap-y-0' : undefined}>
      <div className={`flex ${aligned ? 'items-center' : 'items-baseline'} justify-between gap-3 mb-2`}>
        <label htmlFor={id} className={labelBase}>
          {label}
        </label>
        <button
          type="button"
          onClick={() => setTyped(!typed)}
          disabled={disabled}
          className={`${btnBase} ${btnGhost} text-primary`}
        >
          {typed ? 'Choose from list' : 'Type a model ID'}
        </button>
      </div>
      {typed ? (
        <input
          type="text"
          id={id}
          value={value === inheritValue ? '' : value}
          onChange={(e) => onChange(e.target.value)}
          aria-invalid={notConfigured || undefined}
          aria-describedby={[notConfigured ? requiredMessageId : "", description ? `${id}-help` : ""].filter(Boolean).join(" ") || undefined}
          placeholder={inheritLabel && inheritValue === ''
            ? `Blank: ${inheritLabel.toLowerCase()}`
            : "Provider's exact model ID"}
          spellCheck={false}
          disabled={disabled}
          autoComplete="off"
          className={`${inputBase} w-full`}
        />
      ) : (
        <select
          id={id}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
          aria-invalid={notConfigured || undefined}
          aria-describedby={[notConfigured ? requiredMessageId : "", description ? `${id}-help` : ""].filter(Boolean).join(" ") || undefined}
          className={`w-full min-h-11 sm:min-h-0 ${selectBase} disabled:opacity-50`}
        >
          {inheritLabel && <option value={inheritValue}>{inheritLabel}</option>}
          {unset && <option value="">Not configured</option>}
          {value !== inheritValue && renderOrphan(value, catalog.models)}
          {catalog.models?.map((model) => (
            <option key={model.id} value={model.id}>
              {formatModelLabel(model)}
            </option>
          ))}
        </select>
      )}
      <div>
        {notConfigured && (
          <p id={requiredMessageId} className="mt-1 text-sm text-destructive" role="status">
            Pick a model before processing episodes.
          </p>
        )}
        <CatalogStatus loading={catalog.isLoading} error={catalog.isError} />
        {description && <p id={`${id}-help`} className="mt-1 text-sm text-muted-foreground">{description}</p>}
      </div>
    </div>
  );
}

export default ModelSelect;
