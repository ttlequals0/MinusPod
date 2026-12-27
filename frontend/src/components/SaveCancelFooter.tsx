import { dialogFooterBtn } from './Modal';
import { btnOutline, btnPrimary } from './buttonStyles';
import { DemoDisabled } from './DemoDisabled';

interface SaveCancelFooterProps {
  onCancel: () => void;
  onSave: () => void;
  pending: boolean;
  saveLabel: string;
}

export default function SaveCancelFooter({ onCancel, onSave, pending, saveLabel }: SaveCancelFooterProps) {
  return (
    <div className="flex w-full justify-end gap-2 max-sm:[&>*]:flex-auto">
      <button
        type="button"
        onClick={onCancel}
        disabled={pending}
        className={`${dialogFooterBtn} ${btnOutline}`}
      >
        Cancel
      </button>
      <DemoDisabled>
        <button
          type="button"
          onClick={onSave}
          disabled={pending}
          className={`${dialogFooterBtn} ${btnPrimary}`}
        >
          {pending ? 'Saving...' : saveLabel}
        </button>
      </DemoDisabled>
    </div>
  );
}
