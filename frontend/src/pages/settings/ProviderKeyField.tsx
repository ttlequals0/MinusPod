import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { useState } from 'react';
import type { ProviderName, ProviderStatus, ProviderTestResult } from '../../api/providers';
import { getErrorMessage } from '../../api/client';
import { ConfirmModal } from '../../components/Modal';
import { useTransientState } from '../../hooks/useTransientState';
import { StatusDotBadge, type StatusDotTone } from '../../components/StatusDotBadge';
import { btnBase, btnPrimary, btnOutline } from '../../components/buttonStyles';
import { inputBase } from '../../components/fieldStyles';
import SecretInput from '../../components/SecretInput';
import { DemoDisabled } from '../../components/DemoDisabled';
import { useIsMacApp } from '../../hooks/useIsMacApp';
import RequestHeadersField, { type RequestHeadersChange } from './RequestHeadersField';

interface ProviderKeyFieldProps {
  provider: ProviderName;
  status: ProviderStatus;
  cryptoReady: boolean;
  placeholder: string;
  label?: string;
  helper?: string;
  onSave: (provider: ProviderName, apiKey: string) => Promise<void>;
  onClear: (provider: ProviderName) => Promise<void>;
  onTest: (provider: ProviderName) => Promise<ProviderTestResult>;
  // False when onTest is slow or billable and should only run on the Test button.
  testOnSave?: boolean;
  headerNames?: string[];
  onHeadersChange?: RequestHeadersChange;
}

const CHIP: Record<ProviderStatus['source'], { tone: StatusDotTone; text: string }> = {
  db:   { tone: 'success', text: 'Stored encrypted' },
  env:  { tone: 'warning', text: 'Using env fallback' },
  none: { tone: 'neutral', text: 'Not set' },
};

function StatusChip({ source }: { source: ProviderStatus['source'] }) {
  return <StatusDotBadge tone={CHIP[source].tone} label={CHIP[source].text} />;
}

function ProviderKeyField({
  provider, status, cryptoReady, placeholder, label = 'API key', helper,
  onSave, onClear, onTest, testOnSave = true, headerNames = [], onHeadersChange,
}: ProviderKeyFieldProps) {
  const isMacApp = useIsMacApp();
  const [draft, setDraft] = useState('');
  useUnsavedChanges(draft.length > 0);
  const [busy, setBusy] = useState<'save' | 'test' | 'clear' | null>(null);
  const [testResult, setTestResult] = useState<{ ok: boolean; msg: string } | null>(null);
  const [savedNotice, setSavedNotice] = useTransientState(false, 4000);
  const [error, setError] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);

  const showActions = status.source === 'db' || draft.length > 0;
  // Test reads the saved key from the backend, not the draft, so with an unsaved typed value it would always
  // return "no key configured". Disable Test in that window and explain via the title tooltip.
  const testBlocked = draft.length > 0 && status.source !== 'db';

  async function handleSave() {
    if (!draft) return;
    setBusy('save'); setError(null); setTestResult(null); setSavedNotice(false);
    try {
      await onSave(provider, draft);
      setDraft('');
      // Make the field-clearing intentional: the input goes blank because the
      // key is now encrypted in the DB and we don't echo secrets back. Without
      // this notice, users misread the blank input as "save erased my key".
      setSavedNotice(true);
    } catch (e) {
      setError(getErrorMessage(e, 'Could not save settings.'));
      setBusy(null);
      return;
    }
    if (!testOnSave) { setBusy(null); return; }
    // Check the saved key now; a failed test never undoes the save.
    await handleTest();
  }

  async function doClear() {
    setConfirmClear(false);
    setBusy('clear'); setError(null); setTestResult(null);
    try { await onClear(provider); setDraft(''); }
    catch (e) { setError(getErrorMessage(e, 'Could not clear key.')); }
    finally { setBusy(null); }
  }

  async function handleTest() {
    setBusy('test'); setTestResult(null);
    try {
      const r = await onTest(provider);
      setTestResult({ ok: r.ok, msg: r.ok ? (r.detail || 'OK') : (r.error || r.detail || 'failed') });
    } catch (e) {
      setTestResult({ ok: false, msg: getErrorMessage(e, 'failed') });
    } finally { setBusy(null); }
  }

  if (!cryptoReady) {
    return (
      <div>
        <div className="flex items-center gap-2 mb-2">
          <span className="text-sm font-medium text-foreground">{label}</span>
          <StatusChip source={status.source} />
        </div>
        <p className="text-sm text-muted-foreground">
          {isMacApp ? (
            'Setup required: restart MinusPod from the menu bar to finish setting up secret encryption.'
          ) : (
            <>
              Setup required: set <code className="font-mono">MINUSPOD_MASTER_PASSPHRASE</code> in the container environment to store keys here.
            </>
          )}
          {status.source === 'env' && ' The environment variable is active.'}
        </p>
      </div>
    );
  }

  return (
    <>
    {/* A form wrapper: Chrome warns about a password input outside one. */}
    <form onSubmit={(e) => e.preventDefault()}>
      <div className="flex items-center gap-2 mb-2">
        <label htmlFor={`key-${provider}`} className="text-sm font-medium text-foreground">{label}</label>
        <StatusChip source={status.source} />
      </div>
      <SecretInput
        id={`key-${provider}`}
        aria-describedby={[helper ? `key-${provider}-help` : "", error ? `key-${provider}-error` : ""].filter(Boolean).join(" ") || undefined}
        value={draft}
        disabled={busy !== null}
        onChange={(e) => setDraft(e.target.value)}
        placeholder={status.source === 'db' ? '(stored - enter new value to change)' : placeholder}
        className={`${inputBase} w-full font-mono`}
      />
      {helper && <p id={`key-${provider}-help`} className="mt-1 text-sm text-muted-foreground">{helper}</p>}
      {showActions && (
        <div className="flex items-center gap-2 mt-2">
          <DemoDisabled>
            <button
              type="button"
              disabled={!draft || busy !== null}
              onClick={handleSave}
              className={`${btnBase} ${btnPrimary}`}
            >
              {busy === 'save' ? 'Saving...' : 'Save'}
            </button>
          </DemoDisabled>
          <button
            type="button"
            disabled={busy !== null || testBlocked}
            onClick={handleTest}
            title={testBlocked ? 'Save the key before testing.' : undefined}
            className={`${btnBase} ${btnOutline}`}
          >
            {busy === 'test' ? 'Testing...' : 'Test'}
          </button>
          {status.source === 'db' && (
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => setConfirmClear(true)}
              className={`${btnBase} ${btnOutline} text-destructive`}
            >
              Clear
            </button>
          )}
        </div>
      )}
      {(testResult || savedNotice) && (
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
          {savedNotice && (
            <span className="text-sm text-success">
              Key saved.
            </span>
          )}
          {testResult && (
            <span role="status" className={`text-sm ${testResult.ok ? 'text-success' : 'text-destructive'}`}>
              {testResult.msg}
            </span>
          )}
        </div>
      )}
      {error && <p id={`key-${provider}-error`} role="alert" className="mt-1 text-sm text-destructive">{error}</p>}
      {confirmClear && (
        <ConfirmModal
          title={`Remove stored ${provider} key?`}
          confirmLabel="Remove key"
          busyLabel="Removing..."
          pending={busy === 'clear'}
          onCancel={() => setConfirmClear(false)}
          onConfirm={doClear}
        >
          <p>The environment variable, if one is set, will be used instead.</p>
        </ConfirmModal>
      )}
    </form>
    {onHeadersChange && <RequestHeadersField names={headerNames} onChange={onHeadersChange} />}
    </>
  );
}

export default ProviderKeyField;
