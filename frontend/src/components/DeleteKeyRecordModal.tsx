import { ConfirmModal } from './Modal';

interface DeleteKeyRecordModalProps {
  pending: boolean;
  error?: string | null;
  onCancel: () => void;
  onConfirm: () => void;
}

function DeleteKeyRecordModal({ pending, error, onCancel, onConfirm }: DeleteKeyRecordModalProps) {
  return (
    <ConfirmModal
      title="Delete revoked subscriber key record?"
      confirmLabel="Delete key record"
      busyLabel="Deleting..."
      pending={pending}
      onCancel={onCancel}
      onConfirm={onConfirm}
    >
      <p>This only removes the revoked key record. The URL remains invalid.</p>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </ConfirmModal>
  );
}

export default DeleteKeyRecordModal;
