import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { addNormalization, updateNormalization } from '../api/sponsors';
import { SponsorNormalization, NormalizationCategory } from '../api/types';
import { getErrorMessage } from '../api/client';
import { useDraftClose } from '../hooks/useDraftClose';
import { Modal } from './Modal';
import SaveCancelFooter from './SaveCancelFooter';
import { inputBase, invalidField, labelBase, selectBase } from './fieldStyles';

const CATEGORIES: NormalizationCategory[] = ['sponsor', 'url', 'number', 'phrase'];
const CATEGORY_LABELS: Record<NormalizationCategory, string> = {
  sponsor: 'Sponsor',
  url: 'URL',
  number: 'Number',
  phrase: 'Phrase',
};

interface Props {
  // null = create a new normalization
  normalization: SponsorNormalization | null;
  onClose: () => void;
  onSaved: () => void;
}

function NormalizationEditModal({ normalization, onClose, onSaved }: Props) {
  const queryClient = useQueryClient();
  const isNew = normalization === null;
  const fieldId = useId();
  const titleId = `${fieldId}-title`;
  const errorId = `${fieldId}-error`;

  const [terms, setTerms] = useState(normalization?.terms ?? '');
  const [canonical, setCanonical] = useState(normalization?.canonical ?? '');
  const [category, setCategory] = useState<NormalizationCategory>(
    normalization?.category ?? 'sponsor'
  );
  const [error, setError] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: async () => {
      const t = terms.trim();
      const c = canonical.trim();
      if (!t) throw new Error('Pattern is required.');
      if (!c) throw new Error('Replacement is required.');
      if (isNew) {
        await addNormalization({ terms: t, canonical: c, category });
      } else {
        await updateNormalization(normalization!.id, { terms: t, canonical: c, category });
      }
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['normalizations'] });
      onSaved();
    },
    onError: (e: unknown) => setError(getErrorMessage(e, 'Could not save normalization.')),
  });

  const dirty = terms !== (normalization?.terms ?? '')
    || canonical !== (normalization?.canonical ?? '')
    || category !== (normalization?.category ?? 'sponsor');
  const { requestClose, confirmation } = useDraftClose(dirty, onClose, save.isPending);
  const patternInvalid = !!error && !terms.trim();
  const replacementInvalid = !!error && !!terms.trim() && !canonical.trim();

  return (
    <>
      <Modal
        ariaLabelledBy={titleId}
        onClose={requestClose}
        closeDisabled={save.isPending}
        closeOnEscape={!save.isPending}
        panelClassName="max-w-lg w-full"
        header={(
          <h2 id={titleId} className="text-lg font-semibold text-foreground">
            {isNew ? 'Add normalization' : 'Edit normalization'}
          </h2>
        )}
        footer={(
          <SaveCancelFooter
            onCancel={requestClose}
            onSave={() => save.mutate()}
            pending={save.isPending}
            saveLabel={isNew ? 'Add normalization' : 'Save'}
          />
        )}
      >
        <div className="p-4 space-y-4">
          <div>
            <label htmlFor={`${fieldId}-pattern`} className={labelBase}>
              Pattern <span className="text-muted-foreground font-normal">(regex)</span>
            </label>
            <input
              id={`${fieldId}-pattern`}
              type="text"
              value={terms}
              aria-required="true"
              aria-invalid={patternInvalid}
              aria-describedby={error ? errorId : undefined}
              onChange={(e) => { setTerms(e.target.value); if (error) setError(null); }}
              className={`w-full ${inputBase} ${invalidField} font-mono`}
              placeholder="(?i)acme\s+corp"
            />
          </div>

          <div>
            <label htmlFor={`${fieldId}-replacement`} className={labelBase}>Replacement</label>
            <input
              id={`${fieldId}-replacement`}
              type="text"
              value={canonical}
              aria-required="true"
              aria-invalid={replacementInvalid}
              aria-describedby={error ? errorId : undefined}
              onChange={(e) => { setCanonical(e.target.value); if (error) setError(null); }}
              className={`w-full ${inputBase} ${invalidField}`}
              placeholder="Acme"
            />
          </div>

          <div>
            <label htmlFor={`${fieldId}-category`} className={labelBase}>Category</label>
            <select
              id={`${fieldId}-category`}
              value={category}
              onChange={(e) => setCategory(e.target.value as NormalizationCategory)}
              className={`w-full ${selectBase}`}
            >
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>{CATEGORY_LABELS[c]}</option>
              ))}
            </select>
          </div>

          {error && <p id={errorId} role="alert" className="text-sm text-destructive">{error}</p>}
        </div>
      </Modal>
      {confirmation}
    </>
  );
}

export default NormalizationEditModal;
