/**
 * Tests for the AI Models settings section, including the not-configured
 * placeholder shown when a model setting is an empty string (requires
 * an explicit LLM model instead of a hardcoded fallback).
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import AIModelsSection, { type ReviewStageControls } from './AIModelsSection';
import type { ModelCatalog } from '../../hooks/useModelCatalog';
import type { ClaudeModel } from '../../api/types';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { hasUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { llmState } from '../../test/llmEnabled';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

const models: ClaudeModel[] = [
  { id: 'gpt-5', name: 'GPT-5' },
  { id: 'gpt-5-mini', name: 'GPT-5 Mini' },
];

function catalog(overrides: Partial<ModelCatalog> = {}): ModelCatalog {
  return { models, isLoading: false, isError: false, ...overrides };
}

function section(overrides: Partial<Parameters<typeof AIModelsSection>[0]> = {}) {
  return (
    <AIModelsSection
      detectionCatalog={catalog()}
      verificationCatalog={catalog()}
      chaptersCatalog={catalog()}
      selectedModel="gpt-5"
      verificationModel="gpt-5"
      chaptersModel="gpt-5-mini"
      onSelectedModelChange={() => {}}
      onVerificationModelChange={() => {}}
      onChaptersModelChange={() => {}}
      detectionProvider="primary"
      verificationProvider="same_as_detection"
      chaptersProvider="same_as_detection"
      effectiveChaptersProvider="anthropic"
      onDetectionProviderChange={() => {}}
      onVerificationProviderChange={() => {}}
      onChaptersProviderChange={() => {}}
      modelsRefresh={{ refresh: () => {}, isPending: false, error: null }}
      modelPricingOverrides={{}}
      pricingModelIds={['gpt-5', 'gpt-5-mini']}
      onPricingOverrideUpdate={vi.fn().mockResolvedValue(undefined)}
      {...overrides}
    />
  );
}

function renderSection(overrides: Partial<Parameters<typeof AIModelsSection>[0]> = {}) {
  return render(section(overrides));
}

describe('AIModelsSection: not-configured state', () => {
  it('warns about an inherited native chapter route independently of the model name', () => {
    renderSection({ effectiveChaptersProvider: 'systemone-compatible', chaptersModel: 'gpt-5' });
    expect(screen.getByText(/System One cannot generate chapters/)).toBeTruthy();
  });
  it('renders a selected "Not configured" placeholder for an empty model value', () => {
    renderSection({ selectedModel: '' });
    const select = screen.getByLabelText('Ad detection model') as HTMLSelectElement;
    expect(select.value).toBe('');
    const placeholder = screen.getByRole('option', { name: 'Not configured' }) as HTMLOptionElement;
    expect(placeholder.selected).toBe(true);
  });

  it('shows the helper line under an unconfigured select', () => {
    renderSection({ selectedModel: '' });
    const select = screen.getByLabelText('Ad detection model');
    expect(screen.getByText('Pick a model before processing episodes.')).toBeDefined();
    expect(select.getAttribute('aria-invalid')).toBe('true');
  });

  it('renders a configured value with no placeholder option and no helper line', () => {
    renderSection({ selectedModel: 'gpt-5' });
    const select = screen.getByLabelText('Ad detection model') as HTMLSelectElement;
    expect(select.value).toBe('gpt-5');
    expect(screen.queryByRole('option', { name: 'Not configured' })).toBeNull();
    expect(screen.queryByText('Pick a model before processing episodes.')).toBeNull();
  });

  it('applies the not-configured state independently to each model select', () => {
    renderSection({ selectedModel: 'gpt-5', verificationModel: '', chaptersModel: 'gpt-5-mini' });
    expect((screen.getByLabelText('Ad detection model') as HTMLSelectElement).value).toBe('gpt-5');
    expect((screen.getByLabelText('Verification model') as HTMLSelectElement).value).toBe('');
    expect((screen.getByLabelText('Chapters model') as HTMLSelectElement).value).toBe('gpt-5-mini');
    // One helper line per unconfigured select; here only Verification model is empty.
    expect(screen.getAllByText('Pick a model before processing episodes.')).toHaveLength(1);
  });
});

describe('AIModelsSection: orphaned saved value', () => {
  it('still renders the existing "(current, not in catalog)" option for a value missing from the catalog', () => {
    renderSection({ selectedModel: 'retired-model' });
    expect(screen.getByRole('option', { name: 'retired-model (current, not in catalog)' })).toBeDefined();
    const select = screen.getByLabelText('Ad detection model') as HTMLSelectElement;
    expect(select.value).toBe('retired-model');
  });
});

describe('AIModelsSection: missing selection banner', () => {
  it.each(['selectedModel', 'verificationModel', 'chaptersModel'] as const)(
    'shows the banner when %s is blank even with a populated catalog', (field) => {
      renderSection({ [field]: '' });
      expect(screen.getByText('No model selected from the provider.')).toBeDefined();
    },
  );

  it('does not mistake an empty catalog for a missing model selection', () => {
    renderSection({ detectionCatalog: catalog({ models: [] }), selectedModel: 'private-model' });
    expect(screen.queryByText('No model selected from the provider.')).toBeNull();
  });
});

describe('AIModelsSection: typing a model ID', () => {
  it('swaps the list for a text field and back', async () => {
    const user = userEvent.setup();
    renderSection();
    expect(screen.getByLabelText('Ad detection model').tagName).toBe('SELECT');

    await user.click(screen.getAllByRole('button', { name: 'Type a model ID' })[0]);
    const input = screen.getByLabelText('Ad detection model');
    expect(input.tagName).toBe('INPUT');

    await user.click(screen.getAllByRole('button', { name: 'Choose from list' })[0]);
    expect(screen.getByLabelText('Ad detection model').tagName).toBe('SELECT');
  });

  it('reports what was typed', async () => {
    const user = userEvent.setup();
    const onSelectedModelChange = vi.fn();
    renderSection({ selectedModel: '', onSelectedModelChange });

    await user.click(screen.getAllByRole('button', { name: 'Type a model ID' })[0]);
    await user.type(screen.getByLabelText('Ad detection model'), 'x');

    expect(onSelectedModelChange).toHaveBeenCalledWith('x');
  });

  it('marks a blank typed model ID as invalid and links the accessible requirement message', async () => {
    const user = userEvent.setup();
    renderSection({ selectedModel: '' });

    await user.click(screen.getAllByRole('button', { name: 'Type a model ID' })[0]);

    const input = screen.getByLabelText('Ad detection model');
    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(input.getAttribute('aria-describedby')?.split(' ')).toEqual(['model-required-message', 'model-help']);
    expect(screen.getByText('Pick a model before processing episodes.')).toBeDefined();
  });

  it('switches only the field whose button was clicked', async () => {
    const user = userEvent.setup();
    renderSection();

    await user.click(screen.getAllByRole('button', { name: 'Type a model ID' })[0]);

    expect(screen.getByLabelText('Ad detection model').tagName).toBe('INPUT');
    expect(screen.getByLabelText('Verification model').tagName).toBe('SELECT');
    expect(screen.getByLabelText('Chapters model').tagName).toBe('SELECT');
  });

  it('keeps the orphan option available in list mode', () => {
    renderSection({ selectedModel: 'retired-model' });
    expect(screen.getByLabelText('Ad detection model').tagName).toBe('SELECT');
    expect(screen.getByRole('option', { name: 'retired-model (current, not in catalog)' })).toBeDefined();
  });
});

describe('AIModelsSection: per-stage provider selects', () => {
  it('renders a provider select beside each stage\'s model select', () => {
    renderSection();
    expect(screen.getByLabelText('Ad detection provider')).toBeDefined();
    expect(screen.getByLabelText('Verification provider')).toBeDefined();
    expect(screen.getByLabelText('Chapters provider')).toBeDefined();
  });

  it('defaults detection to "Provider A" and the others to "Same as detection"', () => {
    renderSection();
    expect((screen.getByLabelText('Ad detection provider') as HTMLSelectElement).selectedOptions[0].textContent)
      .toBe('Provider A');
    expect((screen.getByLabelText('Verification provider') as HTMLSelectElement).selectedOptions[0].textContent)
      .toBe('Same as detection');
    expect((screen.getByLabelText('Chapters provider') as HTMLSelectElement).selectedOptions[0].textContent)
      .toBe('Same as detection');
  });

  it('changing the verification provider does not call the detection provider handler', async () => {
    const user = userEvent.setup();
    const onDetectionProviderChange = vi.fn();
    const onVerificationProviderChange = vi.fn();
    renderSection({ onDetectionProviderChange, onVerificationProviderChange });

    await user.selectOptions(screen.getByLabelText('Verification provider'), 'primary');

    expect(onVerificationProviderChange).toHaveBeenCalledWith('primary');
    expect(onDetectionProviderChange).not.toHaveBeenCalled();
  });

  it('lists the verification-specific catalog once its provider diverges from detection', () => {
    renderSection({
      verificationProvider: 'secondary',
      verificationCatalog: catalog({ models: [{ id: 'llama3', name: 'Llama 3' }] }),
      verificationModel: 'llama3',
    });
    const select = screen.getByLabelText('Verification model') as HTMLSelectElement;
    expect(select.value).toBe('llama3');
    expect(within(select).getByRole('option', { name: 'Llama 3' })).toBeDefined();
    expect(within(select).queryByRole('option', { name: 'GPT-5' })).toBeNull();
  });

  it('never borrows the detection catalog for a stage whose own list is missing', () => {
    renderSection({ verificationCatalog: catalog({ models: undefined }) });
    const verifSelect = screen.getByLabelText('Verification model') as HTMLSelectElement;
    expect(within(verifSelect).queryByRole('option', { name: 'GPT-5' })).toBeNull();
    // The saved id stays selected so the field does not read as reset.
    expect(verifSelect.value).toBe('gpt-5');
  });
});

describe('AIModelsSection: secondary provider slot', () => {
  it('hides the Provider B option on every stage select while the secondary provider is off', () => {
    renderSection();
    for (const label of ['Ad detection provider', 'Verification provider', 'Chapters provider']) {
      expect(within(screen.getByLabelText(label)).queryByRole('option', { name: 'Provider B' })).toBeNull();
    }
  });

  it('shows the Provider B option once the secondary provider is enabled', () => {
    renderSection({ secondaryProviderEnabled: true });
    for (const label of ['Ad detection provider', 'Verification provider', 'Chapters provider']) {
      expect(within(screen.getByLabelText(label)).getByRole('option', { name: 'Provider B' })).toBeDefined();
    }
  });

  it('stores the slot value when Provider B is picked', async () => {
    const user = userEvent.setup();
    const onDetectionProviderChange = vi.fn();
    renderSection({ secondaryProviderEnabled: true, onDetectionProviderChange });

    await user.selectOptions(screen.getByLabelText('Ad detection provider'), 'Provider B');

    expect(onDetectionProviderChange).toHaveBeenCalledWith('secondary');
  });
});

describe('AIModelsSection: custom pricing', () => {
  it('restores saved rates when an inactive model is reselected and refreshes changed props', () => {
    const modelPricingOverrides = { 'retired-model': { inputCostPerMtok: 1, outputCostPerMtok: 2 } };
    const view = renderSection({ modelPricingOverrides });
    expect(screen.queryByText('retired-model')).toBeNull();
    view.rerender(section({ modelPricingOverrides, pricingModelIds: ['retired-model'] }));
    expect((screen.getByLabelText('Input') as HTMLInputElement).value).toBe('1');
    view.rerender(section({
      pricingModelIds: ['retired-model'],
      modelPricingOverrides: { 'retired-model': { inputCostPerMtok: 3, outputCostPerMtok: 4 } },
    }));
    expect((screen.getByLabelText('Input') as HTMLInputElement).value).toBe('3');
    view.rerender(section({ pricingModelIds: ['retired-model'], modelPricingOverrides: {} }));
    expect((screen.getByLabelText('Input') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Output') as HTMLInputElement).value).toBe('');
  });

  it('edits the operative alias key and disables its row during saving', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    const modelPricingOverrides = { 'openai/gpt-5': { inputCostPerMtok: 1, outputCostPerMtok: 2 } };
    const props = { pricingModelIds: ['gpt-5'], modelPricingOverrides, onPricingOverrideUpdate };
    const view = renderSection(props);
    expect(screen.queryByText('openai/gpt-5')).toBeNull();
    await user.clear(screen.getByLabelText('Input'));
    await user.clear(screen.getByLabelText('Output'));
    await user.click(screen.getByRole('button', { name: 'Save pricing' }));
    expect(onPricingOverrideUpdate).toHaveBeenCalledWith('openai/gpt-5', null);
    view.rerender(section({ ...props, pricingOverrideSavingModel: 'openai/gpt-5' }));
    expect((screen.getByRole('button', { name: 'Saving...' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('retains conflicting exact prices for distinct active model IDs', () => {
    renderSection({
      pricingModelIds: ['gpt-5', 'gpt-5:free'],
      modelPricingOverrides: {
        'gpt-5': { inputCostPerMtok: 1, outputCostPerMtok: 2 },
        'gpt-5:free': { inputCostPerMtok: 0, outputCostPerMtok: 0 },
      },
    });
    expect(screen.getAllByLabelText('Input').map((input) => (input as HTMLInputElement).value)).toEqual(['1', '0']);
  });

  it('renders explicit zero rates for a free model', () => {
    renderSection({
      modelPricingOverrides: {
        'gpt-5': { inputCostPerMtok: 0, outputCostPerMtok: 0 },
      },
    });

    const inputs = screen.getAllByLabelText('Input') as HTMLInputElement[];
    const outputs = screen.getAllByLabelText('Output') as HTMLInputElement[];
    expect(inputs[0].value).toBe('0');
    expect(outputs[0].value).toBe('0');
  });

  it('saves both positive rates for the selected model', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({ onPricingOverrideUpdate });

    const input = screen.getAllByLabelText('Input')[0];
    const output = screen.getAllByLabelText('Output')[0];
    await user.type(input, '1.25');
    await user.type(output, '4.5');
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(onPricingOverrideUpdate).toHaveBeenCalledWith('gpt-5', {
      inputCostPerMtok: 1.25,
      outputCostPerMtok: 4.5,
    });
  });

  it('sends the cached input rate when set', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({ onPricingOverrideUpdate });

    await user.type(screen.getAllByLabelText('Input')[0], '2');
    await user.type(screen.getAllByLabelText('Output')[0], '8');
    await user.type(screen.getAllByLabelText('Cached input')[0], '0.5');
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(onPricingOverrideUpdate).toHaveBeenCalledWith('gpt-5', {
      inputCostPerMtok: 2,
      outputCostPerMtok: 8,
      cacheReadCostPerMtok: 0.5,
    });
  });

  it('omits the cached input rate when the field is blank', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({ onPricingOverrideUpdate });

    await user.type(screen.getAllByLabelText('Input')[0], '2');
    await user.type(screen.getAllByLabelText('Output')[0], '8');
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    const saved = onPricingOverrideUpdate.mock.calls[0][1];
    expect(saved).toEqual({ inputCostPerMtok: 2, outputCostPerMtok: 8 });
    expect('cacheReadCostPerMtok' in saved).toBe(false);
  });

  it('pre-fills a saved cached input rate and keeps it when only output changes', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({
      modelPricingOverrides: {
        'gpt-5': { inputCostPerMtok: 2, outputCostPerMtok: 8, cacheReadCostPerMtok: 0.5 },
      },
      onPricingOverrideUpdate,
    });

    const cache = screen.getAllByLabelText('Cached input')[0] as HTMLInputElement;
    expect(cache.value).toBe('0.5');
    const output = screen.getAllByLabelText('Output')[0];
    await user.clear(output);
    await user.type(output, '9');
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(onPricingOverrideUpdate).toHaveBeenCalledWith('gpt-5', {
      inputCostPerMtok: 2,
      outputCostPerMtok: 9,
      cacheReadCostPerMtok: 0.5,
    });
  });

  it('rejects a cached input rate without input and output rates', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({ onPricingOverrideUpdate });

    await user.type(screen.getAllByLabelText('Cached input')[0], '0.5');
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(screen.getByText('Enter input and output prices before a cached input price.')).toBeDefined();
    expect(onPricingOverrideUpdate).not.toHaveBeenCalled();
  });

  it('requires both rates', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({ onPricingOverrideUpdate });

    await user.type(screen.getAllByLabelText('Input')[0], '1');
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(screen.getByText('Enter both prices, or leave both blank.')).toBeDefined();
    expect(onPricingOverrideUpdate).not.toHaveBeenCalled();
  });

  it('rejects negative rates before saving', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({ onPricingOverrideUpdate });

    fireEvent.change(screen.getAllByLabelText('Input')[0], {
      target: { value: '-1' },
    });
    fireEvent.change(screen.getAllByLabelText('Output')[0], {
      target: { value: '2' },
    });
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(screen.getByText('Prices must be non-negative numbers.')).toBeDefined();
    expect(onPricingOverrideUpdate).not.toHaveBeenCalled();
  });

  it('clears an override when both rates are blank', async () => {
    const user = userEvent.setup();
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({
      modelPricingOverrides: {
        'gpt-5': { inputCostPerMtok: 1, outputCostPerMtok: 2 },
      },
      onPricingOverrideUpdate,
    });

    await user.clear(screen.getAllByLabelText('Input')[0]);
    await user.clear(screen.getAllByLabelText('Output')[0]);
    await user.click(screen.getAllByRole('button', { name: 'Save pricing' })[0]);

    expect(onPricingOverrideUpdate).toHaveBeenCalledWith('gpt-5', null);
  });

  it('hides inactive overrides without updating their stored rates', () => {
    const onPricingOverrideUpdate = vi.fn().mockResolvedValue(undefined);
    renderSection({
      modelPricingOverrides: {
        'retired-model': { inputCostPerMtok: 1, outputCostPerMtok: 2 },
      },
      onPricingOverrideUpdate,
    });

    expect(screen.queryByText('retired-model')).toBeNull();
    expect(onPricingOverrideUpdate).not.toHaveBeenCalled();
  });
});

describe('AIModelsSection: per-stage catalog states', () => {
  it('shows a loading line rather than the detection catalog while a stage catalog is in flight', () => {
    renderSection({
      secondaryProviderEnabled: true,
      verificationProvider: 'secondary',
      verificationCatalog: catalog({ models: undefined, isLoading: true }),
      verificationModel: 'llama3',
    });
    const select = screen.getByLabelText('Verification model') as HTMLSelectElement;
    expect(within(select).queryByRole('option', { name: 'GPT-5' })).toBeNull();
    expect(select.value).toBe('llama3');
    expect(screen.getByText('Loading models...')).toBeDefined();
  });

  it('shows an error line rather than the detection catalog when a stage catalog fails', () => {
    renderSection({
      secondaryProviderEnabled: true,
      verificationProvider: 'secondary',
      verificationCatalog: catalog({ models: undefined, isError: true }),
      verificationModel: 'llama3',
    });
    const select = screen.getByLabelText('Verification model') as HTMLSelectElement;
    expect(within(select).queryByRole('option', { name: 'GPT-5' })).toBeNull();
    expect(screen.getByText("Could not load this provider's model list. Refresh to try again.")).toBeDefined();
  });

  it('reports the detection catalog state on its own select', () => {
    renderSection({
      detectionCatalog: catalog({ models: undefined, isLoading: true }),
      selectedModel: 'gpt-5',
    });
    const select = screen.getByLabelText('Ad detection model') as HTMLSelectElement;
    expect(select.value).toBe('gpt-5');
    expect(screen.getAllByText('Loading models...')).toHaveLength(1);
  });

  it('shows an error line when the detection catalog fails', () => {
    renderSection({ detectionCatalog: catalog({ models: undefined, isError: true }) });
    expect(screen.getAllByText("Could not load this provider's model list. Refresh to try again.")).toHaveLength(1);
  });

  it('reports the chapters catalog state without touching the other stages', () => {
    renderSection({
      secondaryProviderEnabled: true,
      chaptersProvider: 'secondary',
      chaptersCatalog: catalog({ models: undefined, isError: true }),
    });
    expect(screen.getAllByText("Could not load this provider's model list. Refresh to try again.")).toHaveLength(1);
    expect(screen.queryByText('Loading models...')).toBeNull();
  });
});

describe('AIModelsSection: stored secondary slot while the secondary provider is off', () => {
  it('keeps the stored value selected instead of reading as Provider A', () => {
    renderSection({ detectionProvider: 'secondary' });
    const select = screen.getByLabelText('Ad detection provider') as HTMLSelectElement;
    expect(select.value).toBe('secondary');
    expect(select.selectedOptions[0].textContent).toBe('Provider B (off)');
  });

  it('explains which provider the stage actually runs on', () => {
    renderSection({ detectionProvider: 'secondary' });
    expect(screen.getByText('Provider B is off, so this stage runs on Provider A.')).toBeDefined();
  });

  it('leaves stages that are not on the secondary slot alone', () => {
    renderSection({ detectionProvider: 'secondary' });
    expect(
      within(screen.getByLabelText('Verification provider')).queryByRole('option', { name: 'Provider B (off)' })
    ).toBeNull();
    expect(screen.getAllByText('Provider B is off, so this stage runs on Provider A.')).toHaveLength(1);
  });
});

describe('AIModelsSection: LLM provider None', () => {
  it('disables the section with the reason and does not nag about a missing model', () => {
    llmState.enabled = false;
    renderSection({ selectedModel: '' });
    expectGatedByLlm(screen.getByLabelText('Ad detection model'));
    expectGatedByLlm(screen.getByLabelText('Ad detection provider'));
    expect(screen.queryByText('Pick a model before processing episodes.')).toBeNull();
    expect(screen.queryByText('No model selected from the provider.')).toBeNull();
    expect(screen.queryByText(/Set both prices to estimate cost/)).toBeNull();
    expect((screen.getByRole('button', { name: 'Refresh' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('keeps saved models shown and custom pricing out of the unsaved-changes guard', async () => {
    llmState.enabled = false;
    renderSection();
    expect((screen.getByLabelText('Ad detection model') as HTMLSelectElement).value).toBe('gpt-5');
    const price = screen.getAllByLabelText('Input')[0] as HTMLInputElement;
    expectGatedByLlm(price);
    const before = price.value;
    await userEvent.setup().type(price, '9');
    expect(price.value).toBe(before);
  });

  it('leaves everything enabled when the provider is set', () => {
    renderSection();
    expect(screen.getAllByText(/Set both prices to estimate cost/).length).toBeGreaterThan(0);
    expectNotGatedByLlm(screen.getByLabelText('Ad detection model'));
    expect((screen.getByRole('button', { name: 'Refresh' }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe('AIModelsSection: unsaved pricing under None', () => {
  it('stops reporting a pricing draft as unsaved once the section is disabled', async () => {
    const view = renderSection();
    await userEvent.setup().type(screen.getAllByLabelText('Input')[0], '3');
    expect(hasUnsavedChanges()).toBe(true);
    llmState.enabled = false;
    view.rerender(section());
    expect(hasUnsavedChanges()).toBe(false);
  });
});

describe('AIModelsSection: ad reviewer stage', () => {
  const reviewCatalog = catalog({ models: [
    { id: 'claude-opus-5', name: 'Claude Opus 5' },
    { id: 'jev-latest', name: 'Jev latest' },
  ] });
  function review(over: Partial<ReviewStageControls> = {}): ReviewStageControls {
    return {
      enabled: true, provider: 'same_as_pass', model: 'same_as_pass', catalog: reviewCatalog,
      onProviderChange: vi.fn(), onModelChange: vi.fn(),
      calibrationOnChange: true, onCalibrationOnChangeChange: vi.fn(),
      primaryIsSystemOne: false, secondaryIsSystemOne: false, ...over,
    };
  }
  const renderReview = (r: ReviewStageControls, extra: Partial<Parameters<typeof AIModelsSection>[0]> = {}) =>
    render(<MemoryRouter>{section({ review: r, ...extra })}</MemoryRouter>);

  it('renders after verification with same-as-pass values and the cost guidance', () => {
    renderReview(review());
    const provider = screen.getByLabelText('Ad reviewer provider') as HTMLSelectElement;
    const model = screen.getByLabelText('Ad reviewer model') as HTMLSelectElement;
    expect(provider.value).toBe('same_as_pass');
    expect(Array.from(provider.options).map((o) => o.textContent)).toEqual(['Same as pass', 'Provider A']);
    expect(model.value).toBe('same_as_pass');
    expect(model.disabled).toBe(true);
    expect(screen.getByText(/works best on a more capable one/)).toBeDefined();
    const verification = screen.getByLabelText('Verification model');
    expect(verification.compareDocumentPosition(provider) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('adds Provider B when the secondary provider is on and reports changes', async () => {
    const r = review();
    renderReview(r, { secondaryProviderEnabled: true });
    const provider = screen.getByLabelText('Ad reviewer provider') as HTMLSelectElement;
    expect(Array.from(provider.options).map((o) => o.textContent)).toEqual(['Same as pass', 'Provider A', 'Provider B']);
    await userEvent.setup().selectOptions(provider, 'secondary');
    expect(r.onProviderChange).toHaveBeenCalledWith('secondary');
  });

  it('enables the model with an explicit provider, lists LLM models only and reports changes', async () => {
    const r = review({ provider: 'primary' });
    renderReview(r);
    const model = screen.getByLabelText('Ad reviewer model') as HTMLSelectElement;
    expect(model.closest('fieldset[disabled]')).toBeNull();
    const ids = Array.from(model.options).map((o) => o.value);
    expect(ids).toContain('claude-opus-5');
    expect(ids).not.toContain('jev-latest');
    await userEvent.setup().selectOptions(model, 'claude-opus-5');
    expect(r.onModelChange).toHaveBeenCalledWith('claude-opus-5');
  });

  it('shows the reviewer self-test switch and reports a change', async () => {
    const r = review({ calibrationOnChange: true });
    renderReview(r);
    const toggle = screen.getByRole('switch', { name: 'Run the reviewer self-test when the model changes' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
    expect(screen.getByText('Each run makes 8 LLM calls.')).toBeDefined();
    await userEvent.setup().click(toggle);
    expect(r.onCalibrationOnChangeChange).toHaveBeenCalledWith(false);
  });

  it('disables both controls with a link to Ad reviewer while the reviewer is off', () => {
    renderReview(review({ enabled: false, provider: 'primary', model: 'claude-opus-5' }));
    expect(screen.getByLabelText('Ad reviewer provider').closest('fieldset[disabled]')).not.toBeNull();
    expect(screen.getByLabelText('Ad reviewer model').closest('fieldset[disabled]')).not.toBeNull();
    expect(screen.getByTestId('review-stage-reason').textContent).toContain('Ad reviewer is off');
    expect(screen.getByRole('link', { name: 'Open Ad reviewer' }).getAttribute('href')).toBe('/#ad-reviewer');
    expect(screen.queryByText('Pick a model before processing episodes.')).toBeNull();
  });

  it('disables the stage when no provider can review (System One)', () => {
    renderReview(review({ primaryIsSystemOne: true }));
    expect(screen.getByLabelText('Ad reviewer provider').closest('fieldset[disabled]')).not.toBeNull();
    expect(screen.getByTestId('review-stage-reason').textContent).toContain('System One');
  });

  it('keeps the picker usable and disables only the System One slot when another route exists', () => {
    renderReview(review({ primaryIsSystemOne: true, secondaryIsSystemOne: false }), { secondaryProviderEnabled: true });
    const provider = screen.getByLabelText('Ad reviewer provider') as HTMLSelectElement;
    expect(provider.closest('fieldset[disabled]')).toBeNull();
    expect((within(provider).getByRole('option', { name: /Provider A.*System One/ }) as HTMLOptionElement).disabled).toBe(true);
    expect((within(provider).getByRole('option', { name: /Provider B/ }) as HTMLOptionElement).disabled).toBe(false);
  });

  it('is gated off with the other stages when the LLM provider is None', () => {
    llmState.enabled = false;
    renderReview(review());
    expectGatedByLlm(screen.getByLabelText('Ad reviewer provider'));
  });
});
