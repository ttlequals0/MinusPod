/**
 * Ad detection section: confidence/gap controls plus the 2.76.0 detection tunables (verification floors,
 * pattern-learning floors, differential thresholds). Follows NotificationsSection.test.tsx.
 */
import { useState } from 'react';
import { beforeEach, describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AdDetectionSection from './AdDetectionSection';
import { expectGatedByLlm, expectNotGatedByLlm } from '../../test/llmGate';
import { llmState, setLlmEnabled } from '../../test/llmEnabled';

vi.mock('../../hooks/useLlmEnabled', async () => (await import('../../test/llmEnabled')).llmEnabledMock);
afterEach(() => { llmState.enabled = true; });

interface TunablesState {
  minCutConfidence: number;
  minContentBetweenAdsSeconds: number;
  adDetectionExcludeStartSeconds: number;
  maxAdDurationSeconds: number;
  maxAdDurationConfirmedSeconds: number;
  maxLlmWindowAdSeconds: number;
  maxUncorroboratedCutShare: number;
  verificationMissHoldMinConfidence: number;
  verificationMissAutocutMinConfidence: number;
  learningMinConfidence: number;
  learningMinConfidenceLong: number;
  learningMinPatternDuration: number;
  learningMaxPatternDuration: number;
  differentialMeasuredCorrMax: number;
  differentialHoldMinSeconds: number;
  daiDifferentialOverridesKeep: boolean;
  spliceVetoEnabled: boolean;
  audioAnalysisEnabled: boolean;
  spliceEvidenceEnabled: boolean;
  vadGapCutSpeechlessAdjacent: boolean;
  transcriptDifferentialEnabled: boolean;
}

function defaultState(): TunablesState {
  return {
    minCutConfidence: 0.75,
    minContentBetweenAdsSeconds: 12,
    adDetectionExcludeStartSeconds: 0,
    maxAdDurationSeconds: 300,
    maxAdDurationConfirmedSeconds: 900,
    maxLlmWindowAdSeconds: 420,
    maxUncorroboratedCutShare: 50,
    verificationMissHoldMinConfidence: 0.6,
    verificationMissAutocutMinConfidence: 0,
    learningMinConfidence: 0.85,
    learningMinConfidenceLong: 0.92,
    learningMinPatternDuration: 15,
    learningMaxPatternDuration: 120,
    differentialMeasuredCorrMax: 0.6,
    differentialHoldMinSeconds: 10,
    daiDifferentialOverridesKeep: true,
    spliceVetoEnabled: true,
    audioAnalysisEnabled: true,
    spliceEvidenceEnabled: true,
    vadGapCutSpeechlessAdjacent: false,
    transcriptDifferentialEnabled: true,
  };
}

// Mirrors how Settings.tsx wires this section: controlled state lifted to
// the parent, with a single Commit action standing in for the page's
// batched "Save changes" button (computeChangedFields -> updateSettings).
function Harness({ onCommit, llmEnabled = true }: { onCommit: (payload: TunablesState) => void; llmEnabled?: boolean }) {
  const [state, setState] = useState<TunablesState>(defaultState());
  // Direct-save in Settings.tsx (not part of the batched payload), so it lives outside the state object.
  const [holdForReview, setHoldForReview] = useState(false);
  const patch = <K extends keyof TunablesState>(key: K) => (v: TunablesState[K]) =>
    setState((s) => ({ ...s, [key]: v }));
  setLlmEnabled(llmEnabled);
  return (
    <>
      <AdDetectionSection
        minCutConfidence={state.minCutConfidence}
        onMinCutConfidenceChange={patch('minCutConfidence')}
        minContentBetweenAdsSeconds={state.minContentBetweenAdsSeconds}
        adDetectionExcludeStartSeconds={state.adDetectionExcludeStartSeconds}
        onAdDetectionExcludeStartSecondsChange={patch('adDetectionExcludeStartSeconds')}
        onMinContentBetweenAdsSecondsChange={patch('minContentBetweenAdsSeconds')}
        maxAdDurationSeconds={state.maxAdDurationSeconds}
        onMaxAdDurationSecondsChange={patch('maxAdDurationSeconds')}
        maxAdDurationConfirmedSeconds={state.maxAdDurationConfirmedSeconds}
        onMaxAdDurationConfirmedSecondsChange={patch('maxAdDurationConfirmedSeconds')}
        maxLlmWindowAdSeconds={state.maxLlmWindowAdSeconds}
        onMaxLlmWindowAdSecondsChange={patch('maxLlmWindowAdSeconds')}
        maxUncorroboratedCutShare={state.maxUncorroboratedCutShare}
        onMaxUncorroboratedCutShareChange={patch('maxUncorroboratedCutShare')}
        verificationMissHoldMinConfidence={state.verificationMissHoldMinConfidence}
        onVerificationMissHoldMinConfidenceChange={patch('verificationMissHoldMinConfidence')}
        verificationMissAutocutMinConfidence={state.verificationMissAutocutMinConfidence}
        onVerificationMissAutocutMinConfidenceChange={patch('verificationMissAutocutMinConfidence')}
        learningMinConfidence={state.learningMinConfidence}
        onLearningMinConfidenceChange={patch('learningMinConfidence')}
        learningMinConfidenceLong={state.learningMinConfidenceLong}
        onLearningMinConfidenceLongChange={patch('learningMinConfidenceLong')}
        learningMinPatternDuration={state.learningMinPatternDuration}
        onLearningMinPatternDurationChange={patch('learningMinPatternDuration')}
        learningMaxPatternDuration={state.learningMaxPatternDuration}
        onLearningMaxPatternDurationChange={patch('learningMaxPatternDuration')}
        differentialMeasuredCorrMax={state.differentialMeasuredCorrMax}
        onDifferentialMeasuredCorrMaxChange={patch('differentialMeasuredCorrMax')}
        differentialHoldMinSeconds={state.differentialHoldMinSeconds}
        onDifferentialHoldMinSecondsChange={patch('differentialHoldMinSeconds')}
        daiDifferentialOverridesKeep={state.daiDifferentialOverridesKeep}
        onDaiDifferentialOverridesKeepChange={patch('daiDifferentialOverridesKeep')}
        holdForReview={holdForReview}
        onHoldForReviewChange={setHoldForReview}
        spliceVetoEnabled={state.spliceVetoEnabled}
        onSpliceVetoEnabledChange={patch('spliceVetoEnabled')}
        audioAnalysisEnabled={state.audioAnalysisEnabled}
        onAudioAnalysisEnabledChange={patch('audioAnalysisEnabled')}
        spliceEvidenceEnabled={state.spliceEvidenceEnabled}
        onSpliceEvidenceEnabledChange={patch('spliceEvidenceEnabled')}
        vadGapCutSpeechlessAdjacent={state.vadGapCutSpeechlessAdjacent}
        onVadGapCutSpeechlessAdjacentChange={patch('vadGapCutSpeechlessAdjacent')}
        transcriptDifferentialEnabled={state.transcriptDifferentialEnabled}
        onTranscriptDifferentialEnabledChange={patch('transcriptDifferentialEnabled')}
      />
      <button onClick={() => onCommit(state)}>Commit</button>
    </>
  );
}

beforeEach(() => {
  localStorage.setItem('settings-section-ad-detection', 'true');
});

describe('AdDetectionSection: tunables render with defaults', () => {
  it('shows every new tunable at its default value', () => {
    render(<Harness onCommit={() => {}} />);
    expect((screen.getByLabelText('Ignore ads at episode start (seconds)') as HTMLInputElement).value).toBe('0');
    expect((screen.getByLabelText('Hold floor') as HTMLInputElement).value).toBe('0.6');
    expect((screen.getByLabelText('Pattern-learning floor') as HTMLInputElement).value).toBe('0.85');
    expect((screen.getByLabelText('Pattern-learning floor, long ads') as HTMLInputElement).value).toBe('0.92');
    expect((screen.getByLabelText('Correlation ceiling') as HTMLInputElement).value).toBe('0.6');
    expect((screen.getByLabelText('Hold minimum length (s)') as HTMLInputElement).value).toBe('10');
  });

  it('renders the autocut toggle off by default and hides the autocut floor field', () => {
    render(<Harness onCommit={() => {}} />);
    const toggle = screen.getByRole('switch', { name: 'Enable verification autocut' });
    expect(toggle.getAttribute('aria-checked')).toBe('false');
    expect(screen.queryByLabelText('Autocut floor')).toBeNull();
  });

  it('does not show the "Disabled" badge when the differential hold minimum is non-zero', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.queryByText('Disabled')).toBeNull();
  });
});

describe('AdDetectionSection: autocut toggle', () => {
  it('reveals the autocut floor at 0.5 when switched on, and clears it back to 0 when switched off', async () => {
    render(<Harness onCommit={() => {}} />);
    const user = userEvent.setup();
    const toggle = screen.getByRole('switch', { name: 'Enable verification autocut' });
    await user.click(toggle);
    expect((screen.getByLabelText('Autocut floor') as HTMLInputElement).value).toBe('0.5');
    await user.click(toggle);
    expect(screen.queryByLabelText('Autocut floor')).toBeNull();
  });
});

describe('AdDetectionSection: kept-category override toggle', () => {
  it('is on by default, so an inserted ad in a kept category is still cut', () => {
    render(<Harness onCommit={() => {}} />);
    const toggle = screen.getByRole('switch', { name: 'Cut inserted ads in kept categories' });
    expect(toggle.getAttribute('aria-checked')).toBe('true');
  });

  it('switches off and reports the change to the parent', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('switch', { name: 'Cut inserted ads in kept categories' }));
    await user.click(screen.getByText('Commit'));
    expect(committed!.daiDifferentialOverridesKeep).toBe(false);
  });
});

describe('AdDetectionSection: splice veto toggle', () => {
  const NAME = 'Hold long cuts without splice evidence';

  it('is on by default', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.getByRole('switch', { name: NAME }).getAttribute('aria-checked')).toBe('true');
  });

  it('switches off and reports the change to the parent', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('switch', { name: NAME }));
    await user.click(screen.getByText('Commit'));
    expect(committed!.spliceVetoEnabled).toBe(false);
  });
});

describe.each([
  ['Run local audio analysis', 'audioAnalysisEnabled'],
  ['Collect splice evidence', 'spliceEvidenceEnabled'],
] as const)('AdDetectionSection: %s toggle', (name, field) => {
  it('is on by default', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.getByRole('switch', { name }).getAttribute('aria-checked')).toBe('true');
  });

  it('switches off and reports the change to the parent', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('switch', { name }));
    await user.click(screen.getByText('Commit'));
    expect(committed![field]).toBe(false);
  });
});

describe('AdDetectionSection: speech-free gap toggle', () => {
  const NAME = 'Cut speech-free gaps next to ads';

  it('is off by default', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.getByRole('switch', { name: NAME }).getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText('When a stretch with no speech, usually music, touches an ad, cut it with the ad. Off keeps it.')).toBeDefined();
  });

  it('switches on and reports the change to the parent', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('switch', { name: NAME }));
    await user.click(screen.getByText('Commit'));
    expect(committed!.vadGapCutSpeechlessAdjacent).toBe(true);
  });
});

describe('AdDetectionSection: upstream transcript toggle', () => {
  const NAME = 'Compare with the publisher transcript';

  it('is on by default', () => {
    render(<Harness onCommit={() => {}} />);
    expect(screen.getByRole('switch', { name: NAME }).getAttribute('aria-checked')).toBe('true');
  });

  it('switches off and reports the change to the parent', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('switch', { name: NAME }));
    await user.click(screen.getByText('Commit'));
    expect(committed!.transcriptDifferentialEnabled).toBe(false);
  });
});

describe('AdDetectionSection: differential hold minimum "Disabled" badge', () => {
  it('shows "Disabled" once the field is cleared to 0', async () => {
    render(<Harness onCommit={() => {}} />);
    const user = userEvent.setup();
    const input = screen.getByLabelText('Hold minimum length (s)');
    await user.clear(input);
    await user.type(input, '0');
    expect(screen.getByText('Disabled')).toBeDefined();
  });
});

describe('AdDetectionSection: commit fires the batched save payload with camelCase keys', () => {
  it('produces an UpdateSettingsPayload-shaped object after editing every new tunable', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    const holdFloor = screen.getByLabelText('Hold floor');
    await user.clear(holdFloor);
    await user.type(holdFloor, '0.7');
    holdFloor.blur();

    await user.click(screen.getByRole('switch', { name: 'Enable verification autocut' }));
    const autocutFloor = screen.getByLabelText('Autocut floor');
    await user.clear(autocutFloor);
    await user.type(autocutFloor, '0.8');
    autocutFloor.blur();

    const learningFloor = screen.getByLabelText('Pattern-learning floor');
    await user.clear(learningFloor);
    await user.type(learningFloor, '0.9');
    learningFloor.blur();

    const learningFloorLong = screen.getByLabelText('Pattern-learning floor, long ads');
    await user.clear(learningFloorLong);
    await user.type(learningFloorLong, '0.95');
    learningFloorLong.blur();

    const corrMax = screen.getByLabelText('Correlation ceiling');
    await user.clear(corrMax);
    await user.type(corrMax, '0.4');
    corrMax.blur();

    const holdMinSeconds = screen.getByLabelText('Hold minimum length (s)');
    await user.clear(holdMinSeconds);
    await user.type(holdMinSeconds, '20');
    holdMinSeconds.blur();

    const minSpan = screen.getByLabelText('Learning minimum length (s)');
    await user.clear(minSpan);
    await user.type(minSpan, '20');
    minSpan.blur();

    const maxSpan = screen.getByLabelText('Learning maximum length (s)');
    await user.clear(maxSpan);
    await user.type(maxSpan, '300');
    maxSpan.blur();

    await user.click(screen.getByRole('button', { name: 'Commit' }));

    expect(committed).toEqual({
      minCutConfidence: 0.75,
      minContentBetweenAdsSeconds: 12,
      adDetectionExcludeStartSeconds: 0,
      maxAdDurationSeconds: 300,
      maxAdDurationConfirmedSeconds: 900,
      maxLlmWindowAdSeconds: 420,
      maxUncorroboratedCutShare: 50,
      verificationMissHoldMinConfidence: 0.7,
      verificationMissAutocutMinConfidence: 0.8,
      learningMinConfidence: 0.9,
      learningMinConfidenceLong: 0.95,
      learningMinPatternDuration: 20,
      learningMaxPatternDuration: 300,
      differentialMeasuredCorrMax: 0.4,
      differentialHoldMinSeconds: 20,
      daiDifferentialOverridesKeep: true,
      spliceVetoEnabled: true,
      audioAnalysisEnabled: true,
      spliceEvidenceEnabled: true,
      vadGapCutSpeechlessAdjacent: false,
      transcriptDifferentialEnabled: true,
    });
  });
});

describe('AdDetectionSection: typing a value into the ad-length fields', () => {
  it('accepts a value typed digit by digit through the floor', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    // "120" passes through "1" and "12", both under the 30 floor. Rejecting
    // those keystrokes reverted the field and mangled the rest of the entry.
    const field = screen.getByLabelText('Ad length needing a confirmed sponsor (s)');
    await user.clear(field);
    await user.type(field, '120');
    field.blur();

    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.maxAdDurationSeconds).toBe(120);
  });

  it('clamps an out-of-range entry on blur instead of dropping keystrokes', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    const field = screen.getByLabelText('Longest ad to cut at all (s)');
    await user.clear(field);
    await user.type(field, '5');
    field.blur();

    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.maxAdDurationConfirmedSeconds).toBe(30);
  });

  it('commits the longest single LLM detection and clamps it to its 60 to 900 range', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    const field = screen.getByLabelText('Longest single LLM detection (seconds)');
    await user.clear(field);
    await user.type(field, '5000');
    field.blur();

    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.maxLlmWindowAdSeconds).toBe(900);
  });
});

describe('AdDetectionSection: cut share limit', () => {
  it('commits the limit, clamps it to 0 to 100 and accepts 0 to disable', async () => {
    let committed: TunablesState | null = null;
    render(<Harness onCommit={(payload) => { committed = payload; }} />);
    const user = userEvent.setup();

    const field = screen.getByLabelText('Cut share limit (% of episode)');
    expect((field as HTMLInputElement).value).toBe('50');
    await user.clear(field);
    await user.type(field, '250');
    field.blur();
    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.maxUncorroboratedCutShare).toBe(100);

    await user.clear(field);
    await user.type(field, '0');
    field.blur();
    await user.click(screen.getByRole('button', { name: 'Commit' }));
    expect(committed!.maxUncorroboratedCutShare).toBe(0);
  });
});

describe('AdDetectionSection: LLM provider None', () => {
  it('disables the model-only controls with the reason', () => {
    render(<Harness onCommit={() => {}} llmEnabled={false} />);
    expectGatedByLlm(screen.getByLabelText('Longest single LLM detection (seconds)'));
    expectGatedByLlm(screen.getByLabelText('Hold floor'));
    expectGatedByLlm(screen.getByRole('switch', { name: 'Enable verification autocut' }));
  });

  it('leaves the pattern-learning floors enabled because corrections still teach patterns', () => {
    render(<Harness onCommit={() => {}} llmEnabled={false} />);
    expectNotGatedByLlm(screen.getByLabelText('Pattern-learning floor'));
    expectNotGatedByLlm(screen.getByLabelText('Learning minimum length (s)'));
    expectNotGatedByLlm(screen.getByLabelText('Correlation ceiling'));
  });

  it('enables everything when a provider is set', () => {
    render(<Harness onCommit={() => {}} />);
    expectNotGatedByLlm(screen.getByLabelText('Longest single LLM detection (seconds)'));
    expectNotGatedByLlm(screen.getByLabelText('Hold floor'));
  });
});

describe('AdDetectionSection: hold for review toggle', () => {
  it('reads off by default and explains both states', () => {
    render(<Harness onCommit={() => {}} />);
    const sw = screen.getByRole('switch', { name: 'Hold uncertain detections for review' });
    expect(sw.getAttribute('aria-checked')).toBe('false');
    expect(screen.getByText(/Uncertain detections stay in the audio and wait in Ad review for approval/)).toBeTruthy();
    expect(screen.getByText(/they are listed as Not cut/)).toBeTruthy();
  });

  it('turns on when clicked and is not gated by the LLM provider', async () => {
    render(<Harness onCommit={() => {}} llmEnabled={false} />);
    const sw = screen.getByRole('switch', { name: 'Hold uncertain detections for review' });
    expectNotGatedByLlm(sw);
    await userEvent.click(sw);
    expect(sw.getAttribute('aria-checked')).toBe('true');
  });
});
