import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSyncFromQuery } from '../../hooks/useSyncFromQuery';
import {
  getEmailNotificationSettings, updateEmailNotificationSettings, sendTestEmail,
} from '../../api/settings';
import type { EmailNotificationSettings, EmailNotificationSettingsPayload } from '../../api/settings';
import { useTransientState } from '../../hooks/useTransientState';
import { EVENT_OPTIONS } from './notificationEvents';
import Checkbox from '../../components/Checkbox';
import DraftNumberInput, { parseOptionalNumber } from '../../components/DraftNumberInput';
import { btnBase, btnLg, btnPrimary, btnSecondary, btnGhost } from '../../components/buttonStyles';
import { inputBase, selectBase, labelBase } from '../../components/fieldStyles';
import SecretInput, { PASSWORD_MANAGER_IGNORE } from '../../components/SecretInput';
import { DemoDisabled } from '../../components/DemoDisabled';
import { subCard } from '../../components/pageStyles';

interface EmailDraft {
  enabled: boolean;
  events: string[];
  smtpHost: string;
  smtpPort: string;
  smtpSecurity: 'none' | 'starttls' | 'ssl';
  smtpUsername: string;
  smtpPassword: string;
  fromAddress: string;
  recipients: string;
}

function draftFromSettings(s: EmailNotificationSettings): EmailDraft {
  return {
    enabled: s.enabled,
    events: [...s.events],
    smtpHost: s.smtpHost,
    smtpPort: String(s.smtpPort),
    smtpSecurity: s.smtpSecurity,
    smtpUsername: s.smtpUsername,
    smtpPassword: '',
    fromAddress: s.fromAddress,
    recipients: s.recipients,
  };
}

function EmailSettingsForm() {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<EmailDraft | null>(null);
  const [showPassword, setShowPassword] = useState(false);
  const [testResult, setTestResult] = useTransientState<{ success: boolean; message: string } | null>(null, 4000);

  const { data: settings, isLoading, isError } = useQuery({
    queryKey: ['emailNotifications'],
    queryFn: getEmailNotificationSettings,
  });

  useSyncFromQuery(settings, (s, previous) => {
    if (!draft || (previous && JSON.stringify(draft) === JSON.stringify(draftFromSettings(previous)))) {
      setDraft(draftFromSettings(s));
    }
  });

  const saveMutation = useMutation({
    mutationFn: (payload: EmailNotificationSettingsPayload) =>
      updateEmailNotificationSettings(payload),
    onSuccess: (data) => {
      queryClient.setQueryData(['emailNotifications'], data);
      setDraft(draftFromSettings(data));
      setShowPassword(false);
    },
  });

  const testMutation = useMutation({
    mutationFn: sendTestEmail,
    onSuccess: (data) => setTestResult(data),
    onError: () => setTestResult({ success: false, message: 'Could not send test email.' }),
  });

  const dirty = draft != null && settings != null && (
    draft.enabled !== settings.enabled
    || draft.smtpHost !== settings.smtpHost
    || draft.smtpPort !== String(settings.smtpPort)
    || draft.smtpSecurity !== settings.smtpSecurity
    || draft.smtpUsername !== settings.smtpUsername
    || draft.fromAddress !== settings.fromAddress
    || draft.recipients !== settings.recipients
    || draft.smtpPassword !== ''
    || draft.events.length !== settings.events.length
    || draft.events.some((e) => !settings.events.includes(e))
  );

  useUnsavedChanges(dirty);

  if (isError) {
    return <p className="text-sm text-destructive">Could not load email settings.</p>;
  }
  if (isLoading || !draft) {
    return <p className="text-sm text-muted-foreground">Loading email settings...</p>;
  }

  const savedSendReady = settings != null && settings.enabled
    && !!settings.smtpHost && !!settings.fromAddress && !!settings.recipients;

  function set<K extends keyof EmailDraft>(key: K, value: EmailDraft[K]) {
    setDraft((prev) => (prev ? { ...prev, [key]: value } : prev));
  }

  function toggleEvent(event: string) {
    setDraft((prev) => {
      if (!prev) return prev;
      const events = prev.events.includes(event)
        ? prev.events.filter((e) => e !== event)
        : [...prev.events, event];
      return { ...prev, events };
    });
  }

  function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (!draft) return;
    const port = parseInt(draft.smtpPort, 10);
    const payload: EmailNotificationSettingsPayload = {
      enabled: draft.enabled,
      events: draft.events,
      smtpHost: draft.smtpHost.trim(),
      smtpPort: Number.isNaN(port) ? undefined : port,
      smtpSecurity: draft.smtpSecurity,
      smtpUsername: draft.smtpUsername.trim(),
      fromAddress: draft.fromAddress.trim(),
      recipients: draft.recipients,
    };
    if (draft.smtpPassword) {
      payload.smtpPassword = draft.smtpPassword;
    }
    saveMutation.mutate(payload);
  }

  return (
    <form aria-describedby={saveMutation.isError ? "email-save-error" : undefined} onSubmit={handleSave} className={`${subCard} space-y-4 p-4`}>
      <fieldset disabled={saveMutation.isPending} className="space-y-4">
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div className="sm:col-span-2">
          <label htmlFor="email-smtp-host" className={labelBase}>
            SMTP host
          </label>
          <input
            id="email-smtp-host"
            type="text"
            value={draft.smtpHost}
            onChange={(e) => set('smtpHost', e.target.value)}
            placeholder="mail.example.com"
            className={`${inputBase} w-full`}
          />
        </div>
        <div>
          <label htmlFor="email-smtp-port" className={labelBase}>
            Port
          </label>
          <DraftNumberInput
            id="email-smtp-port"
            min={1}
            max={65535}
            step={1}
            value={parseOptionalNumber(draft.smtpPort)}
            fallback={null}
            parse={parseOptionalNumber}
            onChange={(v) => set('smtpPort', v === null ? '' : String(v))}
            className="w-full"
          />
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div>
          <label htmlFor="email-smtp-security" className={labelBase}>
            Security
          </label>
          <select
            id="email-smtp-security"
            value={draft.smtpSecurity}
            onChange={(e) => set('smtpSecurity', e.target.value as EmailDraft['smtpSecurity'])}
            className={`${selectBase} w-full`}
          >
            <option value="none">None</option>
            <option value="starttls">STARTTLS</option>
            <option value="ssl">SSL/TLS</option>
          </select>
        </div>
        <div>
          <label htmlFor="email-smtp-username" className={labelBase}>
            Username <span className="text-muted-foreground font-normal">(optional)</span>
          </label>
          <input
            id="email-smtp-username"
            type="text"
            value={draft.smtpUsername}
            onChange={(e) => set('smtpUsername', e.target.value)}
            autoComplete="off"
            spellCheck={false}
            autoCorrect="off"
            autoCapitalize="off"
            {...PASSWORD_MANAGER_IGNORE}
            className={`${inputBase} w-full`}
          />
        </div>
        <div>
          <label htmlFor="email-smtp-password" className={labelBase}>
            Password <span className="text-muted-foreground font-normal">(optional)</span>
          </label>
          <div className="relative">
            <SecretInput
              id="email-smtp-password"
              revealed={showPassword}
              value={draft.smtpPassword}
              onChange={(e) => set('smtpPassword', e.target.value)}
              placeholder={settings?.smtpPasswordConfigured
                ? '(stored - enter new value to change)'
                : ''}
              className={`${inputBase} w-full pr-16`}
            />
            <button
              type="button"
              onClick={() => setShowPassword((prev) => !prev)}
              className={`${btnBase} ${btnGhost} absolute right-1 top-1/2 -translate-y-1/2`}
            >
              {showPassword ? 'Hide' : 'Show'}
            </button>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label htmlFor="email-from" className={labelBase}>
            From address
          </label>
          <input
            id="email-from"
            type="email"
            value={draft.fromAddress}
            onChange={(e) => set('fromAddress', e.target.value)}
            placeholder="minuspod@example.com"
            className={`${inputBase} w-full`}
          />
        </div>
        <div>
          <label htmlFor="email-recipients" className={labelBase}>
            Recipients
          </label>
          <input
            id="email-recipients"
            aria-describedby="email-recipients-help"
            type="text"
            value={draft.recipients}
            onChange={(e) => set('recipients', e.target.value)}
            placeholder="you@example.com, other@example.com"
            className={`${inputBase} w-full`}
          />
          <p id="email-recipients-help" className="text-xs text-muted-foreground mt-1">Comma-separated email addresses</p>
        </div>
      </div>

      <div>
        <span className="block text-sm font-medium text-foreground mb-1">Events</span>
        <div className="grid gap-x-6 gap-y-2 sm:grid-cols-2">
          {EVENT_OPTIONS.map((opt) => (
            <Checkbox
              key={opt.value}
              checked={draft.events.includes(opt.value)}
              onChange={() => toggleEvent(opt.value)}
              label={opt.label}
              className="max-sm:min-h-11 max-sm:min-w-11"
            />
          ))}
        </div>
      </div>

      <Checkbox
        checked={draft.enabled}
        onChange={(v) => set('enabled', v)}
        label="Enabled"
        className="flex max-sm:min-h-11 max-sm:min-w-11"
      />

      {saveMutation.isError && (
        <div id="email-save-error" role="alert" className="p-3 rounded-lg bg-destructive/10 text-destructive-on-tint text-sm">
          {(saveMutation.error as Error)?.message || 'Could not save email settings.'}
        </div>
      )}

      <div className="flex items-center gap-2 flex-wrap">
        <DemoDisabled>
          <button
            type="submit"
            disabled={saveMutation.isPending || !dirty}
            className={`${btnLg} ${btnPrimary}`}
          >
            {saveMutation.isPending ? 'Saving...' : 'Save'}
          </button>
        </DemoDisabled>
        <button
          type="button"
          onClick={() => testMutation.mutate()}
          disabled={testMutation.isPending || !savedSendReady || dirty}
          className={`${btnLg} ${btnSecondary}`}
        >
          {testMutation.isPending ? 'Sending...' : 'Send test email'}
        </button>
        {dirty && (
          <span className="text-xs text-muted-foreground">
            The test uses saved settings; save your changes first.
          </span>
        )}
        {!dirty && !savedSendReady && (
          <span className="text-xs text-muted-foreground">
            Save an SMTP host, from address, and recipients, then turn email on to test.
          </span>
        )}
        {testResult && (
          <span className={`text-xs ${testResult.success ? 'text-success' : 'text-destructive'}`}>
            {testResult.message}
          </span>
        )}
      </div>
      </fieldset>
    </form>
  );
}

export default EmailSettingsForm;
