import { useDraftClose } from '../hooks/useDraftClose';
import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { addSponsor, updateSponsor } from '../api/sponsors';
import { Sponsor } from '../api/types';
import { getErrorMessage } from '../api/client';
import { Modal } from './Modal';
import Checkbox from './Checkbox';
import { SEGMENT_CATEGORIES, SEGMENT_CATEGORY_LABELS, type SegmentCategory } from '../utils/segmentCategory';
import SaveCancelFooter from './SaveCancelFooter';
import { inputBase, invalidField, labelBase, selectBase } from './fieldStyles';

interface Props {
  // null = create a new sponsor
  sponsor: Sponsor | null;
  onClose: () => void;
  onSaved: () => void;
}

function SponsorEditModal({ sponsor, onClose, onSaved }: Props) {
  const queryClient = useQueryClient();
  const isNew = sponsor === null;
  const fieldId = useId();

  const [name, setName] = useState(sponsor?.name ?? '');
  const [aliasesText, setAliasesText] = useState((sponsor?.aliases ?? []).join(', '));
  const [category, setCategory] = useState(sponsor?.category ?? '');
  const [segmentCategory, setSegmentCategory] = useState<SegmentCategory | ''>(sponsor?.segment_category ?? '');
  const [isActive, setIsActive] = useState(sponsor?.is_active ?? true);
  const [error, setError] = useState<string | null>(null);

  const parseAliases = () =>
    aliasesText.split(',').map((a) => a.trim()).filter(Boolean);

  const save = useMutation({
    mutationFn: async () => {
      const trimmed = name.trim();
      if (!trimmed) throw new Error('Name is required.');
      const aliases = parseAliases();
      const cat = category.trim() || undefined;
      const segment = segmentCategory || null;

      if (isNew) {
        await addSponsor({ name: trimmed, aliases, category: cat, segment_category: segment });
      } else {
        await updateSponsor(sponsor!.id, {
          name: trimmed,
          aliases,
          category: cat,
          segment_category: segment,
          is_active: isActive,
        });
      }
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['sponsors'] });
      onSaved();
    },
    onError: (e: unknown) => setError(getErrorMessage(e, 'Could not save sponsor.')),
  });

  const dirty = name !== (sponsor?.name ?? '') || aliasesText !== (sponsor?.aliases ?? []).join(', ')
    || category !== (sponsor?.category ?? '') || segmentCategory !== (sponsor?.segment_category ?? '')
    || isActive !== (sponsor?.is_active ?? true);
  const { requestClose, confirmation } = useDraftClose(dirty, onClose, save.isPending);

  const titleId = `${fieldId}-title`;

  return (
    <>
      <Modal
        ariaLabelledBy={titleId}
        onClose={requestClose}
        closeDisabled={save.isPending}
        closeOnEscape={!save.isPending}
        panelClassName="max-w-lg w-full"
        header={(
          <h2 id={titleId} className="min-w-0 truncate text-lg font-semibold text-foreground" title={isNew ? 'Add sponsor' : `Edit ${sponsor!.name}`}>
            {isNew ? 'Add sponsor' : `Edit ${sponsor!.name}`}
          </h2>
        )}
        footer={(
          <SaveCancelFooter
            onCancel={requestClose}
            onSave={() => save.mutate()}
            pending={save.isPending}
            saveLabel={isNew ? 'Add sponsor' : 'Save'}
          />
        )}
      >
        <div className="p-4 space-y-4">
          <div>
            <label htmlFor={`${fieldId}-name`} className={labelBase}>Name</label>
            <input
              type="text"
              id={`${fieldId}-name`}
              value={name}
              aria-required="true"
              aria-invalid={!!error && !name.trim()}
              aria-describedby={error ? `${fieldId}-error` : undefined}
              onChange={(e) => { setName(e.target.value); if (error) setError(null); }}
              className={`w-full ${inputBase} ${invalidField}`}
              placeholder="Sponsor name"
            />
          </div>

        <div>
          <label htmlFor={`${fieldId}-aliases`} className={labelBase}>
            Aliases <span className="text-muted-foreground font-normal">(comma separated)</span>
          </label>
          <input
            type="text"
            id={`${fieldId}-aliases`}
            value={aliasesText}
            onChange={(e) => setAliasesText(e.target.value)}
            className={`w-full ${inputBase}`}
            placeholder="alt name, abbreviation"
          />
        </div>

        <div>
          <label htmlFor={`${fieldId}-category`} className={labelBase}>Category</label>
          <input
            type="text"
            id={`${fieldId}-category`}
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            className={`w-full ${inputBase}`}
            placeholder="e.g. technology"
          />
        </div>

        <div>
          <label htmlFor="sponsor-segment-category" className={labelBase}>
            Segment category
          </label>
          <select
            id="sponsor-segment-category"
            aria-describedby={`${fieldId}-segment-help`}
            value={segmentCategory}
            onChange={(e) => setSegmentCategory(e.target.value as SegmentCategory | '')}
            className={`w-full ${selectBase}`}
          >
            <option value="">Let detection decide</option>
            {SEGMENT_CATEGORIES.map((c) => (
              <option key={c} value={c}>{SEGMENT_CATEGORY_LABELS[c]}</option>
            ))}
          </select>
          <p id={`${fieldId}-segment-help`} className="mt-1 text-xs text-muted-foreground">
            Overrides the detected category for this sponsor.
          </p>
        </div>

        {!isNew && (
          <div className="flex items-center gap-2">
            <Checkbox
              checked={isActive}
              onChange={setIsActive}
              label="Active"
            />
            <span className="text-xs text-muted-foreground">
              (inactive sponsors are excluded from detection)
            </span>
          </div>
        )}

        {error && <p id={`${fieldId}-error`} role="alert" className="text-sm text-destructive">{error}</p>}
      </div>
    </Modal>
    {confirmation}
    </>
  );
}

export default SponsorEditModal;
