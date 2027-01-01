import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import LLMProviderSection from './LLMProviderSection';
import type { ProvidersResponse } from '../../api/providers';
import { LLM_PROVIDERS } from '../../api/types';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { llmState } from '../../test/llmEnabled';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

const providersState: ProvidersResponse = {
  cryptoReady: true,
  anthropic: { configured: true, source: 'db' },
  openai: { configured: false, source: 'none' },
  openrouter: { configured: false, source: 'none' },
  whisper: { configured: false, source: 'none' },
  ollama: { configured: false, source: 'none' },
  typesafe: { configured: false, source: 'none' },
  'systemone-compatible': { configured: false, source: 'none' },
};

function renderSection(overrides: Partial<Parameters<typeof LLMProviderSection>[0]> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
    <LLMProviderSection
      llmProvider="anthropic"
      openaiBaseUrl=""
      systemoneBaseUrl=""
      pricingSourceMode="auto"
      onProviderChange={vi.fn()}
      onBaseUrlChange={vi.fn()}
      onSystemOneBaseUrlChange={vi.fn()}
      onPricingSourceModeChange={vi.fn()}
      providersState={providersState}
      onProviderKeySave={vi.fn().mockResolvedValue(undefined)}
      onProviderKeyClear={vi.fn().mockResolvedValue(undefined)}
      onProviderKeyTest={vi.fn().mockResolvedValue({ ok: true })}
      onProviderHeadersChange={vi.fn().mockResolvedValue(undefined)}
      onConnectionTest={vi.fn().mockResolvedValue({ ok: true, reachable: true, detail: 'OK' })}
      llmJsonSchemaEnabled={false}
      onLlmJsonSchemaEnabledChange={vi.fn()}
      secondaryProviderEnabled={false}
      onSecondaryProviderEnabledChange={vi.fn()}
      secondaryProvider="openrouter"
      onSecondaryProviderChange={vi.fn()}
      secondaryProviderBaseUrl=""
      onSecondaryProviderBaseUrlChange={vi.fn()}
      secondaryProviderApiKeyConfigured={false}
      onSecondaryProviderKeySave={vi.fn().mockResolvedValue(undefined)}
      onSecondaryProviderKeyClear={vi.fn().mockResolvedValue(undefined)}
      secondaryProviderHeaderNames={[]}
      onSecondaryProviderHeadersChange={vi.fn().mockResolvedValue(undefined)}
      onSecondaryConnectionTest={vi.fn().mockResolvedValue({ ok: true, reachable: true, detail: 'OK' })}
      providerRequestsPerMin={0}
      onProviderRequestsPerMinChange={vi.fn()}
      providerRequestsPerDay={0}
      onProviderRequestsPerDayChange={vi.fn()}
      providerRequestsPerDayResetTimezone="UTC"
      onProviderRequestsPerDayResetTimezoneChange={vi.fn()}
      secondaryProviderRequestsPerMin={0}
      onSecondaryProviderRequestsPerMinChange={vi.fn()}
      secondaryProviderRequestsPerDay={0}
      onSecondaryProviderRequestsPerDayChange={vi.fn()}
      secondaryProviderRequestsPerDayResetTimezone="UTC"
      onSecondaryProviderRequestsPerDayResetTimezoneChange={vi.fn()}
      providerTokensPerMin={0}
      onProviderTokensPerMinChange={vi.fn()}
      secondaryProviderTokensPerMin={0}
      onSecondaryProviderTokensPerMinChange={vi.fn()}
      providerATimeoutSeconds={null}
      onProviderATimeoutSecondsChange={vi.fn()}
      providerAMaxRetries={null}
      onProviderAMaxRetriesChange={vi.fn()}
      providerBTimeoutSeconds={null}
      onProviderBTimeoutSecondsChange={vi.fn()}
      providerBMaxRetries={null}
      onProviderBMaxRetriesChange={vi.fn()}
      primaryAccountChanged={false}
      secondaryAccountChanged={false}
      primaryPending={{}}
      secondaryPending={{}}
      affectedRunsActions={{ primary: 'requeue', secondary: 'requeue' }}
      accountNote={null}
      onDismissAccountNote={vi.fn()}
      onAffectedRunsActionChange={vi.fn()}
      {...overrides}
    />
    </QueryClientProvider>,
  );
}

describe('LLMProviderSection: Provider A / Provider B labeling', () => {
  it('labels the two slots Provider A and Provider B', () => {
    renderSection({ secondaryProviderEnabled: true });
    expect(screen.getByText('Provider A')).toBeDefined();
    expect(screen.getByRole('switch', { name: 'Enable provider B' })).toBeDefined();
    expect(screen.getByLabelText('Provider B type')).toBeDefined();
    expect(screen.queryByText(/secondary/i)).toBeNull();
    expect(screen.queryByText(/primary/i)).toBeNull();
  });

  it('shows timeout and retries per provider with type defaults as placeholders', () => {
    renderSection({ secondaryProviderEnabled: true, llmProvider: 'anthropic', secondaryProvider: 'ollama' });
    expect((screen.getByLabelText('Provider A request timeout (seconds)') as HTMLInputElement).placeholder).toBe('120');
    expect((screen.getByLabelText('Provider A max retries') as HTMLInputElement).placeholder).toBe('3');
    expect((screen.getByLabelText('Provider B request timeout (seconds)') as HTMLInputElement).placeholder).toBe('600');
    expect((screen.getByLabelText('Provider B max retries') as HTMLInputElement).placeholder).toBe('2');
    expect(screen.getAllByText('Blank uses the provider default. 0 sends one request with no retries.')).toHaveLength(2);
  });

  it('accepts fractional native timeouts without imposing chat timeout limits', async () => {
    const onProviderATimeoutSecondsChange = vi.fn();
    renderSection({ llmProvider: 'typesafe', secondaryProviderEnabled: true, secondaryProvider: 'anthropic', onProviderATimeoutSecondsChange });
    const native = screen.getByLabelText('Provider A request timeout (seconds)') as HTMLInputElement;
    await userEvent.setup().type(native, '0.25');
    expect(onProviderATimeoutSecondsChange).toHaveBeenLastCalledWith(0.25);
    expect(native.validity.valid).toBe(true);
    expect(native.max).toBe('');
    const chat = screen.getByLabelText('Provider B request timeout (seconds)') as HTMLInputElement;
    expect(chat.min).toBe('10');
    expect(chat.max).toBe('3600');
    expect(chat.step).toBe('1');
  });
});

describe('LLMProviderSection: JSON schema response format toggle', () => {
  it.each([LLM_PROVIDERS.OPENAI_COMPATIBLE, LLM_PROVIDERS.OLLAMA])('shows the toggle for %s', (llmProvider) => {
    renderSection({ llmProvider });
    expect(screen.getByRole('switch', { name: 'JSON schema response format' })).toBeTruthy();
  });

  it('hides the toggle for anthropic', () => {
    renderSection();
    expect(screen.queryByRole('switch', { name: 'JSON schema response format' })).toBeNull();
  });
});

describe('LLMProviderSection: secondary provider toggle', () => {
  it('hides every secondary control until the toggle is on', () => {
    renderSection();
    expect(screen.queryByLabelText('Provider B type')).toBeNull();
    expect(screen.queryByLabelText('OpenRouter API key')).toBeNull();
  });

  it('fires only onSecondaryProviderEnabledChange when the toggle is clicked, leaving primary untouched', async () => {
    const user = userEvent.setup();
    const onSecondaryProviderEnabledChange = vi.fn();
    const onProviderChange = vi.fn();
    const onBaseUrlChange = vi.fn();
    renderSection({ onSecondaryProviderEnabledChange, onProviderChange, onBaseUrlChange });

    await user.click(screen.getByRole('switch', { name: 'Enable provider B' }));

    expect(onSecondaryProviderEnabledChange).toHaveBeenCalledWith(true);
    expect(onProviderChange).not.toHaveBeenCalled();
    expect(onBaseUrlChange).not.toHaveBeenCalled();
  });
});

describe('LLMProviderSection: secondary provider block, once enabled', () => {
  it('shows the primary native test failure detail', async () => {
    const onProviderKeyTest = vi.fn().mockResolvedValue({ ok: false, detail: 'HTTP 401' });
    renderSection({
      llmProvider: 'typesafe',
      providersState: { ...providersState, typesafe: providersState.anthropic },
      onProviderKeyTest,
    });
    const form = screen.getByLabelText('TypeSafe API key').closest('form') as HTMLElement;
    await userEvent.setup().click(within(form).getByRole('button', { name: 'Test' }));
    expect(await within(form).findByText('HTTP 401')).toBeTruthy();
  });

  it('keeps native tests available without stage models and shows connection-only results in both slots', async () => {
    const user = userEvent.setup();
    const detail = 'Connection successful. Inference not tested.';
    const result = { ok: true, reachable: true, detail, validation: 'model_catalog', inferenceChecked: false };
    const onProviderKeyTest = vi.fn().mockResolvedValue(result);
    const onConnectionTest = vi.fn().mockResolvedValue(result);
    const onSecondaryConnectionTest = vi.fn().mockResolvedValue(result);
    renderSection({
      llmProvider: 'typesafe',
      providersState: { ...providersState, typesafe: providersState.anthropic },
      secondaryProviderEnabled: true,
      secondaryProvider: 'systemone-compatible',
      secondaryProviderApiKeyConfigured: true,
      onProviderKeyTest, onConnectionTest, onSecondaryConnectionTest,
    });

    const primary = screen.getByLabelText('TypeSafe API key').closest('form') as HTMLElement;
    const secondary = screen.getByLabelText('System One API key').closest('form') as HTMLElement;
    for (const container of [primary, secondary]) {
      await user.click(within(container).getByRole('button', { name: 'Test' }));
      expect(await within(container).findByText(detail)).toBeTruthy();
    }
    for (const button of screen.getAllByRole('button', { name: 'Test connection' })) {
      await user.click(button);
    }
    expect(screen.getAllByRole('status').map((status) => status.textContent)).toEqual([detail, detail, detail, detail]);
    expect(onProviderKeyTest).toHaveBeenCalledWith('typesafe');
    expect(onConnectionTest).toHaveBeenCalledWith('typesafe', undefined);
    expect(onSecondaryConnectionTest).toHaveBeenCalledTimes(2);
  });

  it('exposes the same controls as the primary block: type select, key field, connection test', () => {
    renderSection({ secondaryProviderEnabled: true });
    expect(screen.getByLabelText('Provider B type')).toBeDefined();
    expect(screen.getByLabelText('OpenRouter API key')).toBeDefined();
    expect(screen.getAllByRole('button', { name: 'Test connection' }).length).toBeGreaterThan(0);
  });

  it('offers a placeholder instead of a silent first option when no type is saved', () => {
    renderSection({ secondaryProviderEnabled: true, secondaryProvider: '' });
    const select = screen.getByLabelText('Provider B type') as HTMLSelectElement;
    expect(select.value).toBe('');
    expect(within(select).getByRole('option', { name: 'Choose a provider' })).toBeDefined();
  });

  it('shows a base URL field and its own connection test for a configurable-endpoint secondary type', async () => {
    const user = userEvent.setup();
    const onSecondaryConnectionTest = vi.fn().mockResolvedValue({ ok: true, reachable: true, detail: 'OK' });
    const onConnectionTest = vi.fn().mockResolvedValue({ ok: true, reachable: true, detail: 'OK' });
    renderSection({
      secondaryProviderEnabled: true,
      secondaryProvider: 'ollama',
      secondaryProviderBaseUrl: 'http://localhost:11434/v1',
      onSecondaryConnectionTest,
      onConnectionTest,
    });

    const baseUrlInput = screen.getByLabelText('Provider B base URL');
    expect(baseUrlInput).toBeDefined();
    const container = baseUrlInput.closest('div') as HTMLElement;
    await user.click(within(container).getByRole('button', { name: 'Test connection' }));

    expect(onSecondaryConnectionTest).toHaveBeenCalledWith('ollama', 'http://localhost:11434/v1');
    expect(onConnectionTest).not.toHaveBeenCalled();
  });

  it('passes the current secondary provider type to the connection test for a fixed-endpoint type', async () => {
    const user = userEvent.setup();
    const onSecondaryConnectionTest = vi.fn().mockResolvedValue({ ok: true, reachable: true, detail: 'OK' });
    renderSection({
      secondaryProviderEnabled: true,
      secondaryProvider: 'openrouter',
      onSecondaryConnectionTest,
    });

    // Both the primary (default "anthropic") and secondary blocks are
    // fixed-endpoint types here, so scope to the secondary block's own
    // container rather than matching either "Test connection" button.
    const secondaryContainer = screen.getByLabelText('Provider B type').closest('.space-y-4') as HTMLElement;
    await user.click(within(secondaryContainer).getByRole('button', { name: 'Test connection' }));

    expect(onSecondaryConnectionTest).toHaveBeenCalledWith('openrouter', undefined);
  });

  it('routes the secondary type select to its own handler, not the primary one', async () => {
    const user = userEvent.setup();
    const onProviderChange = vi.fn();
    const onSecondaryProviderChange = vi.fn();
    renderSection({ secondaryProviderEnabled: true, onProviderChange, onSecondaryProviderChange });

    await user.selectOptions(screen.getByLabelText('Provider B type'), 'ollama');

    expect(onSecondaryProviderChange).toHaveBeenCalledWith('ollama');
    expect(onProviderChange).not.toHaveBeenCalled();
  });

  it('saves the secondary key through the secondary handler, not the primary one', async () => {
    const user = userEvent.setup();
    const onProviderKeySave = vi.fn().mockResolvedValue(undefined);
    const onSecondaryProviderKeySave = vi.fn().mockResolvedValue(undefined);
    renderSection({ secondaryProviderEnabled: true, onProviderKeySave, onSecondaryProviderKeySave });

    const keyInput = screen.getByLabelText('OpenRouter API key');
    await user.type(keyInput, 'sk-or-v1-secondary');
    const form = keyInput.closest('form') as HTMLElement;
    await user.click(within(form).getByRole('button', { name: 'Save' }));

    expect(onSecondaryProviderKeySave).toHaveBeenCalledWith('sk-or-v1-secondary');
    expect(onProviderKeySave).not.toHaveBeenCalled();
  });

  it('shows the configured key status independently of the primary key', () => {
    renderSection({ secondaryProviderEnabled: true, secondaryProviderApiKeyConfigured: true });
    const secondaryKeyField = screen.getByLabelText('OpenRouter API key').closest('form') as HTMLElement;
    expect(within(secondaryKeyField).getByText('Stored encrypted')).toBeDefined();
  });
});

describe('LLMProviderSection: manual request-rate limits', () => {
  it('renders primary RPM/RPD/TPM inputs and fires the primary change handlers', async () => {
    const user = userEvent.setup();
    const onProviderRequestsPerMinChange = vi.fn();
    const onProviderTokensPerMinChange = vi.fn();
    renderSection({ onProviderRequestsPerMinChange, onProviderTokensPerMinChange });

    const rpm = screen.getByLabelText('Requests per minute') as HTMLInputElement;
    expect(screen.getByLabelText('Requests per day')).toBeDefined();
    const tpm = screen.getByLabelText('Tokens per minute') as HTMLInputElement;
    await user.type(rpm, '5');
    expect(onProviderRequestsPerMinChange).toHaveBeenCalledWith(5);
    await user.type(tpm, '250000');
    expect(onProviderTokensPerMinChange).toHaveBeenCalledWith(250000);
  });

  it('renders the limit inputs for every primary provider type', () => {
    for (const provider of ['anthropic', 'openai-compatible', 'ollama', 'openrouter'] as const) {
      const { unmount } = renderSection({ llmProvider: provider });
      expect(screen.getByLabelText('Requests per minute')).toBeDefined();
      expect(screen.getByLabelText('Requests per day')).toBeDefined();
      expect(screen.getByLabelText('Tokens per minute')).toBeDefined();
      unmount();
    }
  });

  it('shows one RPM input with the secondary provider off', () => {
    renderSection();
    expect(screen.getAllByLabelText('Requests per minute').length).toBe(1);
  });

  it('shows a second RPM input once the secondary provider is on', () => {
    renderSection({ secondaryProviderEnabled: true });
    expect(screen.getAllByLabelText('Requests per minute').length).toBe(2);
  });
});

describe('LLMProviderSection: rate-limit grouping', () => {
  it('separates the primary and secondary limits with their own legends', () => {
    renderSection({ secondaryProviderEnabled: true });
    const groups = screen.getAllByRole('group');
    const legends = groups.map((g) => g.querySelector('legend')?.textContent);
    expect(legends).toContain('Provider A rate limits');
    expect(legends).toContain('Provider B rate limits');
  });
});

describe('LLMProviderSection: daily limit reset timezone', () => {
  it('renders the field with the help text for the primary slot only until B is on', () => {
    renderSection();
    expect(screen.getAllByLabelText('Daily limit resets in').length).toBe(1);
    const tzInput = screen.getByLabelText('Daily limit resets in') as HTMLInputElement;
    expect(tzInput.value).toBe('UTC');
    const help = screen.getByText('Resets at midnight in the chosen timezone.');
    expect(tzInput.getAttribute('aria-describedby')).toBe(help.id);
  });

  it('renders a second field for the secondary slot with its own value', () => {
    renderSection({
      secondaryProviderEnabled: true,
      providerRequestsPerDayResetTimezone: 'Europe/Paris',
      secondaryProviderRequestsPerDayResetTimezone: 'Asia/Tokyo',
    });
    const fields = screen.getAllByLabelText('Daily limit resets in');
    expect(fields.map((f) => (f as HTMLInputElement).value)).toEqual(['Europe/Paris', 'Asia/Tokyo']);
  });

  it('reports a pick through the matching change handler', async () => {
    const onPrimary = vi.fn();
    const onSecondary = vi.fn();
    renderSection({
      secondaryProviderEnabled: true,
      onProviderRequestsPerDayResetTimezoneChange: onPrimary,
      onSecondaryProviderRequestsPerDayResetTimezoneChange: onSecondary,
    });
    const [primary, secondary] = screen.getAllByLabelText('Daily limit resets in');
    await userEvent.click(primary);
    await userEvent.type(primary, 'los angeles{Enter}');
    expect(onPrimary).toHaveBeenCalledWith('America/Los_Angeles');
    await userEvent.click(secondary);
    await userEvent.type(secondary, 'tokyo{Enter}');
    expect(onSecondary).toHaveBeenCalledWith('Asia/Tokyo');
  });
});

describe('LLMProviderSection: None provider', () => {
  const options = (select: HTMLElement) =>
    within(select).getAllByRole('option').map((option) => option.textContent);

  it('offers None in the primary provider select only', () => {
    renderSection({ secondaryProviderEnabled: true });
    expect(options(screen.getByLabelText('Provider'))).toContain('None');
    expect(options(screen.getByLabelText('Provider B type'))).not.toContain('None');
  });

  it('reports the choice through the select', async () => {
    const onProviderChange = vi.fn();
    renderSection({ onProviderChange });
    await userEvent.setup().selectOptions(screen.getByLabelText('Provider'), 'none');
    expect(onProviderChange).toHaveBeenCalledWith('none');
  });

  it('shows only the select and a note when None is chosen', () => {
    llmState.enabled = false;
    renderSection({ llmProvider: 'none' });
    expect((screen.getByLabelText('Provider') as HTMLSelectElement).value).toBe('none');
    expect(screen.getByText(/No model calls are made/)).toBeDefined();
    expect(screen.queryByLabelText('Anthropic API key')).toBeNull();
    expect(screen.queryByLabelText('Provider A request timeout (seconds)')).toBeNull();
    expect(screen.queryByLabelText('Requests per minute')).toBeNull();
  });

  it('keeps the provider select editable and gates the model-only settings from the saved flag', () => {
    llmState.enabled = false;
    renderSection({ llmProvider: 'none' });
    expectNotGatedByLlm(screen.getByLabelText('Provider'));
    expectGatedByLlm(screen.getByLabelText('Pricing source'));
    expectGatedByLlm(screen.getByRole('switch', { name: 'Enable provider B' }));
  });

  it('does not gate from the pending select value before the save lands', () => {
    renderSection({ llmProvider: 'none' });
    expectNotGatedByLlm(screen.getByLabelText('Pricing source'));
  });

  it('tells the operator to save before the toggle takes effect', () => {
    renderSection({ llmProvider: 'none' });
    expect(screen.getByText('Save to turn off all model features.')).toBeDefined();
    expect(screen.queryByText(/No model calls are made/)).toBeNull();
  });

  it('shows the saved-state note once the saved flag is off', () => {
    llmState.enabled = false;
    renderSection({ llmProvider: 'none' });
    expect(screen.getByText(/No model calls are made\. Ads are cut by saved patterns, audio fingerprints and SponsorBlock marks; mark ads to add patterns\./)).toBeDefined();
    expect(screen.queryByText('Save to turn off all model features.')).toBeNull();
    const fieldset = screen.getByLabelText('Pricing source').closest('fieldset')!;
    expect(document.getElementById(fieldset.getAttribute('aria-describedby')!)?.textContent).toContain('No model calls are made');
  });

  it('never points the fieldset at a note that is not on screen', () => {
    llmState.enabled = false;
    renderSection({ llmProvider: 'anthropic' });
    const fieldset = screen.getByLabelText('Pricing source').closest('fieldset')!;
    expect(document.getElementById(fieldset.getAttribute('aria-describedby')!)?.textContent).toBe('LLM provider is set to None.');
  });

  it('labels the free pricing option Free, not None', () => {
    renderSection();
    const select = screen.getByLabelText('Pricing source') as HTMLSelectElement;
    expect(within(select).getByRole('option', { name: 'Free (local models)' }).getAttribute('value')).toBe('free');
    expect(screen.getByText('Auto picks by provider. Choose Free only if your endpoint serves free local models.')).toBeDefined();
  });
});

describe('LLMProviderSection: no-LLM notice', () => {
  it('explains the limits and links the docs when the provider is None', () => {
    renderSection({ llmProvider: 'none' });
    const note = screen.getByTestId('no-llm-notice');
    expect(note.textContent).toContain('only ads MinusPod already knows are cut');
    expect(note.querySelector('a')?.getAttribute('href')).toContain('#running-without-an-llm');
  });

  it('is absent for a real provider', () => {
    renderSection({ llmProvider: 'anthropic' });
    expect(screen.queryByTestId('no-llm-notice')).toBeNull();
  });
});
