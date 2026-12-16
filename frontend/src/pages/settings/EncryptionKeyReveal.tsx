import { EncryptionKeyDisplay, useEncryptionKey } from '../../components/EncryptionKeyField';
import { btnBase, btnSecondary } from '../../components/buttonStyles';

// Reveals the generated encryption key on request and hides it again.
function EncryptionKeyReveal() {
  const { key, error, loading, load, hide } = useEncryptionKey();
  return (
    <div className="space-y-3">
      {key ? (
        <>
          <EncryptionKeyDisplay keyText={key} />
          <button type="button" onClick={hide} className={`${btnBase} ${btnSecondary}`}>Hide encryption key</button>
        </>
      ) : (
        <button type="button" onClick={load} disabled={loading} className={`${btnBase} ${btnSecondary}`}>
          {loading ? 'Loading...' : 'Show encryption key'}
        </button>
      )}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </div>
  );
}

export default EncryptionKeyReveal;
