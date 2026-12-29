import { hasUnsavedChanges } from '../../hooks/useUnsavedChanges';
/**
 * Tests for the Notifications settings section: email settings form
 * (render, save payload shape, test button) and the webhook list still
 * rendering under its sub-heading.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import NotificationsSection from './NotificationsSection';
import type { EmailNotificationSettings } from '../../api/settings';
import SearchableSectionGroup from '../../components/SearchableSectionGroup';
import { SettingsBulkCollapseProvider, type SettingsBulkCollapseSignal } from '../../context/SettingsBulkCollapseContext';

const EMAIL_SECTION_KEY = 'settings-section-notifications-email';
const WEBHOOKS_SECTION_KEY = 'settings-section-notifications-webhooks';
const NOTIFICATIONS_SECTION_KEY = 'settings-section-notifications';

const mockGetEmail = vi.fn();
const mockUpdateEmail = vi.fn();
const mockSendTest = vi.fn();
const mockGetWebhooks = vi.fn();
const mockCreateWebhook = vi.fn();
const mockTestWebhook = vi.fn();
const mockGetTimezone = vi.fn();
const mockUpdateTimezone = vi.fn();

vi.mock('../../api/settings', () => ({
  getWebhooks: (...a: unknown[]) => mockGetWebhooks(...a),
  createWebhook: (...a: unknown[]) => mockCreateWebhook(...a),
  updateWebhook: vi.fn(),
  deleteWebhook: vi.fn(),
  testWebhook: (...a: unknown[]) => mockTestWebhook(...a),
  validateTemplate: vi.fn(),
  getEmailNotificationSettings: (...a: unknown[]) => mockGetEmail(...a),
  updateEmailNotificationSettings: (...a: unknown[]) => mockUpdateEmail(...a),
  sendTestEmail: (...a: unknown[]) => mockSendTest(...a),
  getNotificationTimezone: (...a: unknown[]) => mockGetTimezone(...a),
  updateNotificationTimezone: (...a: unknown[]) => mockUpdateTimezone(...a),
}));

function makeSettings(overrides: Partial<EmailNotificationSettings> = {}): EmailNotificationSettings {
  return {
    enabled: true,
    events: ['Episode Failed'],
    smtpHost: 'mail.example.com',
    smtpPort: 587,
    smtpSecurity: 'starttls',
    smtpUsername: '',
    smtpPasswordConfigured: false,
    fromAddress: 'minuspod@example.com',
    recipients: 'op@example.com',
    ...overrides,
  };
}

function makeClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: 0 },
      mutations: { retry: false },
    },
  });
}

function sectionTree(
  bulkSignal: SettingsBulkCollapseSignal | null = null,
) {
  return (
    <SettingsBulkCollapseProvider value={bulkSignal}>
      <QueryClientProvider client={makeClient()}>
        <NotificationsSection />
      </QueryClientProvider>
    </SettingsBulkCollapseProvider>
  );
}

function searchableSectionTree() {
  return (
    <QueryClientProvider client={makeClient()}>
      <SearchableSectionGroup
        placeholder="Search notifications"
        ariaLabel="Search notifications"
        clearLabel="Clear notification search"
      >
        <NotificationsSection />
      </SearchableSectionGroup>
    </QueryClientProvider>
  );
}

function renderSection() {
  return render(sectionTree());
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  mockGetEmail.mockResolvedValue(makeSettings());
  mockGetWebhooks.mockResolvedValue([
    { id: 'wh1', url: 'http://hook.example.com/x', events: ['Episode Failed'],
      enabled: true, payloadTemplate: null, contentType: 'application/json' },
  ]);
  mockGetTimezone.mockResolvedValue({ timezone: 'UTC' });
});

describe('NotificationsSection', () => {
  it('renders email fields from query data and the webhook list', async () => {
    renderSection();
    await waitFor(() => {
      expect((screen.getByLabelText('SMTP host') as HTMLInputElement).value).toBe('mail.example.com');
    });
    expect((screen.getByLabelText('From address') as HTMLInputElement).value).toBe('minuspod@example.com');
    expect((screen.getByLabelText('Recipients') as HTMLInputElement).value).toBe('op@example.com');
    const smtpUsername = document.getElementById('email-smtp-username') as HTMLInputElement;
    expect(smtpUsername.getAttribute('data-1p-ignore')).toBe('');
    expect(smtpUsername.getAttribute('data-bwignore')).toBe('true');
    expect(smtpUsername.getAttribute('data-lpignore')).toBe('true');
    expect(smtpUsername.getAttribute('data-form-type')).toBe('other');
    expect(smtpUsername.getAttribute('data-protonpass-ignore')).toBe('true');
    expect(screen.getByRole('heading', { name: 'Notifications' })).toBeDefined();
    expect(screen.getByRole('heading', { name: 'Email' })).toBeDefined();
    expect(screen.getByRole('heading', { name: 'Webhooks' })).toBeDefined();
    expect(screen.getByText('http://hook.example.com/x')).toBeDefined();
  });

  it('persists email and webhook collapse state independently', async () => {
    const user = userEvent.setup();
    const view = renderSection();
    const emailToggle = screen.getByRole('button', { name: 'Email' });
    const webhooksToggle = screen.getByRole('button', { name: 'Webhooks' });

    await user.click(emailToggle);

    expect(emailToggle.getAttribute('aria-expanded')).toBe('false');
    expect(webhooksToggle.getAttribute('aria-expanded')).toBe('true');
    expect(JSON.parse(localStorage.getItem(EMAIL_SECTION_KEY)!)).toBe(false);
    expect(JSON.parse(localStorage.getItem(WEBHOOKS_SECTION_KEY)!)).toBe(true);

    view.unmount();
    renderSection();
    expect(screen.getByRole('button', { name: 'Email' }).getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByRole('button', { name: 'Webhooks' }).getAttribute('aria-expanded')).toBe('true');
  });

  it('keeps an email draft mounted while the subsection and parent are collapsed', async () => {
    const user = userEvent.setup();
    renderSection();
    const smtpHost = await screen.findByLabelText('SMTP host');
    await user.type(smtpHost, 'draft');
    await user.click(screen.getByRole('button', { name: 'Email' }));
    await user.click(screen.getByRole('button', { name: 'Email' }));

    expect((screen.getByLabelText('SMTP host') as HTMLInputElement).value).toBe('mail.example.comdraft');
    await user.click(screen.getByRole('button', { name: 'Notifications' }));
    await user.click(screen.getByRole('button', { name: 'Notifications' }));
    expect((screen.getByLabelText('SMTP host') as HTMLInputElement).value).toBe('mail.example.comdraft');
  });

  it.each([
    ['notifications', ['Email', 'Webhooks']],
    ['webhooks', ['Webhooks']],
  ])('searching "%s" reveals matching collapsed sections and restores saved states', async (query, titles) => {
    localStorage.setItem(EMAIL_SECTION_KEY, 'false');
    localStorage.setItem(WEBHOOKS_SECTION_KEY, 'false');
    const user = userEvent.setup();
    render(searchableSectionTree());
    const search = screen.getByRole('textbox', { name: 'Search notifications' });

    await user.type(search, query);
    for (const title of titles) {
      expect(screen.getByRole('button', { name: title }).getAttribute('aria-expanded')).toBe('true');
    }
    if (query === 'webhooks') {
      expect(screen.getByRole('button', { name: 'Email' }).getAttribute('aria-expanded')).toBe('false');
    }

    await user.click(screen.getByRole('button', { name: 'Clear notification search' }));
    expect(screen.getByRole('button', { name: 'Email' }).getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByRole('button', { name: 'Webhooks' }).getAttribute('aria-expanded')).toBe('false');
  });

  it('keeps Email searchable while settings load, then shows fields without changing the query', async () => {
    let resolveEmail!: (settings: EmailNotificationSettings) => void;
    mockGetEmail.mockImplementation(() => new Promise<EmailNotificationSettings>((resolve) => {
      resolveEmail = resolve;
    }));
    const user = userEvent.setup();
    render(searchableSectionTree());

    await user.type(screen.getByRole('textbox', { name: 'Search notifications' }), 'notifications');
    expect(screen.getByRole('button', { name: 'Email' }).getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByText('Send email notifications through your own SMTP server when the selected events happen.')).toBeDefined();

    resolveEmail(makeSettings());
    expect(await screen.findByLabelText('SMTP host')).toBeDefined();
  });

  it('keeps the Email error visible when searching notifications', async () => {
    mockGetEmail.mockRejectedValue(new Error('offline'));
    const user = userEvent.setup();
    render(searchableSectionTree());

    await user.type(screen.getByRole('textbox', { name: 'Search notifications' }), 'notifications');
    expect(screen.getByRole('button', { name: 'Email' }).getAttribute('aria-expanded')).toBe('true');
    expect(await screen.findByText('Could not load email settings.')).toBeDefined();
  });

  it('responds to settings expand and collapse all signals', () => {
    const view = renderSection();
    view.rerender(sectionTree({ seq: 1, open: false }));
    expect(screen.getByRole('button', { name: 'Notifications' }).getAttribute('aria-expanded')).toBe('false');
    expect(JSON.parse(localStorage.getItem(NOTIFICATIONS_SECTION_KEY)!)).toBe(false);
    expect(JSON.parse(localStorage.getItem(EMAIL_SECTION_KEY)!)).toBe(false);
    expect(JSON.parse(localStorage.getItem(WEBHOOKS_SECTION_KEY)!)).toBe(false);

    view.rerender(sectionTree({ seq: 2, open: true }));
    expect(screen.getByRole('button', { name: 'Notifications' }).getAttribute('aria-expanded')).toBe('true');
    expect(JSON.parse(localStorage.getItem(NOTIFICATIONS_SECTION_KEY)!)).toBe(true);
    expect(JSON.parse(localStorage.getItem(EMAIL_SECTION_KEY)!)).toBe(true);
    expect(JSON.parse(localStorage.getItem(WEBHOOKS_SECTION_KEY)!)).toBe(true);
  });

  it('shows the full webhook URL and event label', async () => {
    const longUrl = `https://hooks.example.com/${'pathsegment'.repeat(12)}`;
    mockGetWebhooks.mockResolvedValue([
      { id: 'wh-long', url: longUrl, events: ['Service Offline'], enabled: true,
        payloadTemplate: null, contentType: 'application/json' },
    ]);
    const view = renderSection();

    const webhooksSection = view.container.querySelector<HTMLElement>(`[data-search-key="${WEBHOOKS_SECTION_KEY}"]`);
    expect(webhooksSection).not.toBeNull();
    expect(await within(webhooksSection!).findByText(longUrl)).toBeDefined();
    expect(within(webhooksSection!).getByText('Service Offline')).toBeDefined();
  });

  it('loads and saves the notification timezone', async () => {
    mockUpdateTimezone.mockResolvedValue({ timezone: 'America/New_York' });
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect((screen.getByLabelText('Timezone') as HTMLInputElement).value).toBe('UTC');
    });
    await user.click(screen.getByLabelText('Timezone'));
    await user.type(screen.getByLabelText('Timezone'), 'America/New_York{Enter}');
    await user.click(screen.getByRole('button', { name: 'Save timezone' }));
    await waitFor(() => expect(mockUpdateTimezone).toHaveBeenCalledWith('America/New_York'));
  });

  it('saves the draft without smtpPassword when the field is empty', async () => {
    mockUpdateEmail.mockResolvedValue(makeSettings({ smtpHost: 'new.example.com' }));
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect((screen.getByLabelText('SMTP host') as HTMLInputElement).value).toBe('mail.example.com');
    });
    const host = screen.getByLabelText('SMTP host');
    await user.clear(host);
    await user.type(host, 'new.example.com');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdateEmail).toHaveBeenCalledOnce());
    const payload = mockUpdateEmail.mock.calls[0][0];
    expect(payload.smtpHost).toBe('new.example.com');
    expect(payload).not.toHaveProperty('smtpPassword');
  });

  it('includes smtpPassword when typed', async () => {
    mockUpdateEmail.mockResolvedValue(makeSettings({ smtpPasswordConfigured: true }));
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect(screen.getByLabelText(/Password/)).toBeDefined();
    });
    await user.type(screen.getByLabelText(/Password/), 'hunter2');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mockUpdateEmail).toHaveBeenCalledOnce());
    expect(mockUpdateEmail.mock.calls[0][0].smtpPassword).toBe('hunter2');
  });

  it('sends a test email and shows the inline result', async () => {
    mockSendTest.mockResolvedValue({ success: true, message: 'Test email sent to 1 recipient(s)' });
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect((screen.getByRole('button', { name: 'Send test email' }) as HTMLButtonElement).disabled).toBe(false);
    });
    await user.click(screen.getByRole('button', { name: 'Send test email' }));
    await waitFor(() => {
      expect(screen.getByText('Test email sent to 1 recipient(s)')).toBeDefined();
    });
  });

  it('disables the test button when saved settings are not send-ready', async () => {
    mockGetEmail.mockResolvedValue(makeSettings({ enabled: false }));
    renderSection();
    await waitFor(() => {
      expect((screen.getByRole('button', { name: 'Send test email' }) as HTMLButtonElement).disabled).toBe(true);
    });
    expect(mockSendTest).not.toHaveBeenCalled();
  });

  it('shows the per-event summary message after a webhook test', async () => {
    mockTestWebhook.mockResolvedValue({
      success: true,
      results: [
        { event: 'Episode Failed', delivered: true },
        { event: 'Auth Failure', delivered: true },
      ],
      message: '2 of 2 test payloads delivered',
    });
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect(screen.getByText('http://hook.example.com/x')).toBeDefined();
    });
    await user.click(screen.getByRole('button', { name: 'Test' }));
    await waitFor(() => {
      expect(screen.getByText('2 of 2 test payloads delivered')).toBeDefined();
    });
    expect(mockTestWebhook).toHaveBeenCalledWith('wh1');
  });

  it('shows an uncertain result when webhook creation loses its response', async () => {
    mockGetWebhooks.mockResolvedValue([]);
    mockCreateWebhook.mockRejectedValue(new Error(
      'The server did not confirm this change. It may have completed. Check the current state before trying again.',
    ));
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByText('No webhooks yet.')).toBeDefined());
    await user.click(screen.getByRole('button', { name: 'Add webhook' }));
    await user.type(screen.getByLabelText('URL'), 'https://example.com/hook');
    const eventChoices = screen.getAllByLabelText('Episode Failed');
    await user.click(eventChoices[eventChoices.length - 1]);
    await user.click(screen.getByRole('button', { name: 'Create webhook' }));

    expect(await screen.findByText(/may have completed/)).toBeDefined();
    expect(mockCreateWebhook).toHaveBeenCalledTimes(1);
  });

  it('shows a partial-failure summary message when some events fail to deliver', async () => {
    mockTestWebhook.mockResolvedValue({
      success: false,
      results: [
        { event: 'Episode Failed', delivered: true },
        { event: 'Auth Failure', delivered: false },
      ],
      message: '1 of 2 test payloads delivered',
    });
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect(screen.getByText('http://hook.example.com/x')).toBeDefined();
    });
    await user.click(screen.getByRole('button', { name: 'Test' }));
    const message = await screen.findByText('1 of 2 test payloads delivered');
    expect(message.className).toContain('text-destructive');
  });

  it('shows the summary as a warning when a template fell back for some events', async () => {
    mockTestWebhook.mockResolvedValue({
      success: true,
      results: [
        { event: 'Episode Failed', delivered: true, templateFallback: false },
        { event: 'Auth Failure', delivered: true, templateFallback: true },
      ],
      message: '2 of 2 test payloads delivered; template could not render for 1 event (default payload used): Auth Failure',
    });
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect(screen.getByText('http://hook.example.com/x')).toBeDefined();
    });
    await user.click(screen.getByRole('button', { name: 'Test' }));
    const message = await screen.findByText(/template could not render for 1 event/);
    expect(message.className).toContain('text-warning');
  });

  it('disables the test button while the draft is dirty', async () => {
    renderSection();
    const user = userEvent.setup();
    await waitFor(() => {
      expect((screen.getByLabelText('SMTP host') as HTMLInputElement).value).toBe('mail.example.com');
    });
    await user.type(screen.getByLabelText('SMTP host'), 'x');
    expect((screen.getByRole('button', { name: 'Send test email' }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText(/uses saved settings/)).toBeDefined();
  });
});


describe('independent notification drafts', () => {
  it('preserves email and timezone drafts across a background refresh and clears only saved drafts', async () => {
    const user = userEvent.setup();
    const client = makeClient();
    render(<QueryClientProvider client={client}><NotificationsSection /></QueryClientProvider>);
    const host = await screen.findByLabelText('SMTP host');
    const original = makeSettings();
    await user.clear(host);
    await user.type(host, original.smtpHost + '.draft');
    await user.click(screen.getByLabelText('Timezone'));
    await user.type(screen.getByLabelText('Timezone'), 'America/New_York{Enter}');
    expect(hasUnsavedChanges()).toBe(true);
    act(() => {
      client.setQueryData(['emailNotifications'], { ...original, smtpPort: original.smtpPort + 1 });
      client.setQueryData(['notificationTimezone'], { timezone: 'Europe/London' });
    });
    expect((host as HTMLInputElement).value).toBe(original.smtpHost + '.draft');
    expect((screen.getByLabelText('Timezone') as HTMLInputElement).value).toBe('America/New_York');
    mockUpdateTimezone.mockRejectedValueOnce(new Error('Save failed'));
    await user.click(screen.getByRole('button', { name: 'Save timezone' }));
    await screen.findByRole('alert');
    expect((screen.getByLabelText('Timezone') as HTMLInputElement).value).toBe('America/New_York');
    expect(hasUnsavedChanges()).toBe(true);
    mockUpdateTimezone.mockResolvedValueOnce({ timezone: 'America/New_York' });
    await user.click(screen.getByRole('button', { name: 'Save timezone' }));
    await waitFor(() => expect((screen.getByRole('button', { name: 'Save timezone' }) as HTMLButtonElement).disabled).toBe(true));
    expect(hasUnsavedChanges()).toBe(true);
    mockUpdateEmail.mockResolvedValueOnce({ ...original, smtpHost: original.smtpHost + '.draft' });
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(hasUnsavedChanges()).toBe(false));
  });

  it('requires an explicit discard before closing a webhook draft', async () => {
    const user = userEvent.setup();
    renderSection();
    await screen.findByLabelText('SMTP host');
    await user.click(screen.getByRole('button', { name: 'Add webhook' }));
    await user.type(screen.getByLabelText('URL', { exact: true }), 'http://hook.example.com/x');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    const dialog = screen.getByRole('dialog', { name: 'Discard unsaved changes?' });
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect((screen.getByLabelText('URL', { exact: true }) as HTMLInputElement).value).toBe('http://hook.example.com/x');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'Discard changes' }));
    expect(screen.queryByLabelText('URL', { exact: true })).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(hasUnsavedChanges()).toBe(false);
  });
});
