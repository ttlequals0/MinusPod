import { useState } from 'react';
import CollapsibleSection from '../../components/CollapsibleSection';
import ConfirmResetButton from './ConfirmResetButton';
import ToggleSwitch from '../../components/ToggleSwitch';
import PromptField from './PromptField';
import NumberInput from '../../components/NumberInput';
import { Link } from 'react-router';
import { labelBase, focusRing, underToggle } from '../../components/fieldStyles';
import { btnBase, btnOutline, touchTarget } from '../../components/buttonStyles';
import ExternalLink from '../../components/ExternalLink';
import { DemoExplainer } from '../../components/DemoExplainer';
import { IS_DEMO } from '../../demo/flag';
import { ApiError, getErrorMessage } from '../../api/client';
import type { ReviewerAudioProbe } from '../../api/types';
import { formatDateTime } from '../../utils/format';
import { LlmGate } from './LlmGate';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';
import { InfoNotice, REVIEWER_DOCS_URL } from '../../components/InfoNotice';

const AUDIO_DOCS_URL = 'https://minuspod.app/docs/llm-providers/#what-is-sent-to-the-llm-provider';

// One sentence per probe state; the provider's own message shows beneath it.
export function audioProbeText(probe: ReviewerAudioProbe): string {
  const who = [probe.provider, probe.model].filter(Boolean).join(' ') || 'The review model';
  const when = probe.checkedAt ? ` Checked ${formatDateTime(probe.checkedAt)}.` : '';
  switch (probe.state) {
    case 'heard': return `${who} heard the test clips.${when}`;
    case 'deaf': return `${who} did not tell silence from a tone in the test clips, so no audio is sent.${when}`;
    case 'rejected': return `${who} refused the test audio, so no audio is sent.${when}`;
    case 'error': return `The test could not finish for ${who}, so no audio is sent. Try again.${when}`;
    default: return 'Not tested for the current review model. Audio is sent only after a test passes.';
  }
}

export interface ReviewerState {
  enabled: boolean;
  // 'same_as_pass' inherits both provider and model from whichever pass is
  // being reviewed; reviewModel is only consulted when this is explicit.
  provider: string;
  model: string;
  maxShift: number;
  reviewPrompt: string;
  resurrectPrompt: string;
  reviewPromptOverride: string;
  resurrectPromptOverride: string;
  parallelAds: number;
  audioEnabled: boolean;
  audioPadding: number;
  calibrationOnChange: boolean;
  updatePatterns: boolean;
  minTrimThreshold: number;
}

interface AdReviewerSectionProps {
  reviewer: ReviewerState;
  onChange: (next: ReviewerState) => void;
  audioProbe?: ReviewerAudioProbe;
  // True while the form holds unsaved edits; the probe tests the saved route.
  audioTestDisabled?: boolean;
  onTestAudio?: () => Promise<ReviewerAudioProbe>;
  onResetPrompts: () => void;
  resetIsPending: boolean;
  // Resolved provider and model the reviewer runs on, chosen under AI models.
  runsOn: string;
  // Per-prompt reset (issue #626); the override fields have no button of
  // their own since resetting the base prompt clears its override too.
  reviewPromptIsDefault?: boolean;
  // The API says the review stage resolves to System One, so the reviewer cannot run.
  needsLlm?: boolean;
  // An LLM is configured on a route the reviewer can run on; the Recommended notice needs it.
  reviewerCanRun?: boolean;
  resurrectPromptIsDefault?: boolean;
  onResetReviewPrompt?: () => void;
  onResetResurrectPrompt?: () => void;
}

function AdReviewerSection({
  reviewer,
  onChange,
  audioProbe,
  audioTestDisabled = false,
  onTestAudio,
  onResetPrompts,
  resetIsPending,
  runsOn,
  reviewPromptIsDefault,
  needsLlm = false,
  reviewerCanRun = false,
  resurrectPromptIsDefault,
  onResetReviewPrompt,
  onResetResurrectPrompt,
}: AdReviewerSectionProps) {
  const llmEnabled = useLlmEnabled();
  const recommend = reviewerCanRun && !reviewer.enabled && !needsLlm;
  const [tested, setTested] = useState<ReviewerAudioProbe | null>(null);
  const [seenProbe, setSeenProbe] = useState(audioProbe);
  const [testing, setTesting] = useState(false);
  const [testError, setTestError] = useState<string | null>(null);
  // A fresh probe from the server replaces the one this session ran.
  if (audioProbe !== seenProbe) {
    setSeenProbe(audioProbe);
    setTested(null);
  }
  const probe = tested ?? audioProbe;

  async function handleTestAudio() {
    if (!onTestAudio) return;
    setTesting(true);
    setTestError(null);
    try {
      setTested(await onTestAudio());
    } catch (e) {
      setTestError(e instanceof ApiError && e.status === 429
        ? 'Too many audio tests. Try again in an hour.'
        : getErrorMessage(e, 'Could not test audio support.'));
    } finally {
      setTesting(false);
    }
  }

  const update = <K extends keyof ReviewerState>(key: K, value: ReviewerState[K]) =>
    onChange({ ...reviewer, [key]: value });

  return (
    <CollapsibleSection
      title="Ad reviewer"
      subtitle="Reviews each detected ad and confirms, adjusts, or rejects it before the cut."
      anchorId="ad-reviewer"
    >
      <LlmGate
        disabled={!llmEnabled}
        id="ad-reviewer"
        className="space-y-6 max-sm:[&_input]:min-h-11 max-sm:[&_select]:min-h-11 max-sm:[&_button]:min-h-11"
      >
        {recommend && (
          <InfoNotice testId="ad-reviewer-recommended" docsHref={REVIEWER_DOCS_URL} docsLabel="About the ad reviewer">
            <strong className="font-medium">Recommended.</strong> Turn on the ad reviewer to check each proposed cut and fix boundaries. Works best on a more capable model than detection.
          </InfoNotice>
        )}
        {reviewer.enabled && needsLlm && (
          <InfoNotice testId="ad-reviewer-needs-llm">
            The reviewer is on but does not run while detection uses System One. Pick a chat provider under AI models.
          </InfoNotice>
        )}
        {/* Reviewer behavior */}
        <div className="space-y-6">
          <div>
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={reviewer.enabled}
                onChange={(v) => update('enabled', v)}
                ariaLabel="Enable ad reviewer"
              />
              <span className="text-sm font-medium text-foreground">
                Enable ad reviewer
              </span>
            </label>
            <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
              Adds one LLM call per detected ad. Helps on comedy, fiction and news podcasts with editorial mentions.
            </p>
          </div>

          <p className="text-sm text-muted-foreground" data-testid="ad-reviewer-runs-on">
            Runs on: <span className="text-foreground">{runsOn}</span>.{' '}
            <Link to="#ai-models" className={`${touchTarget} text-primary hover:underline ${focusRing}`}>Change in AI models</Link>
          </p>

          <div>
            <label htmlFor="reviewMaxBoundaryShift" className={labelBase}>
              Max boundary shift
            </label>
            <div className="flex items-center gap-3">
              {/* Clamp on edit so an empty or out-of-range value never reaches Save (the backend rejects them). */}
              <NumberInput
                id="reviewMaxBoundaryShift"
                value={reviewer.maxShift}
                min={1}
                max={600}
                fallback={60}
                parse={(s) => parseInt(s, 10)}
                onCommit={(v) => update('maxShift', v)}
              />
              <span className="text-sm text-muted-foreground">seconds (1-600)</span>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">
              Caps how far the reviewer can move a boundary when it adjusts.
            </p>
          </div>

          <div>
            <label htmlFor="reviewerParallelAds" className={labelBase}>
              Parallel ad reviews
            </label>
            <div className="flex items-center gap-3">
              <NumberInput
                id="reviewerParallelAds"
                value={reviewer.parallelAds}
                min={1}
                max={32}
                step={1}
                fallback={4}
                parse={(s) => parseInt(s, 10)}
                onCommit={(v) => update('parallelAds', v)}
              />
              <span className="text-sm text-muted-foreground">ads at a time (1-32)</span>
            </div>
            <p className="mt-2 text-sm text-muted-foreground">
              Higher values increase provider load.
            </p>
          </div>
        </div>

        {/* Audio review */}
        <div className="pt-6 border-t border-border space-y-6" data-testid="ad-reviewer-audio">
          <div>
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={reviewer.audioEnabled}
                onChange={(v) => update('audioEnabled', v)}
                ariaLabel="Send audio to the ad reviewer"
              />
              <span className="text-sm font-medium text-foreground">
                Send audio to the ad reviewer
              </span>
            </label>
            <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
              Sends short audio clips of candidate ads to your LLM provider. Requires a review model that can hear audio; use the test below to check.
            </p>
            <div className={underToggle}>
              <ExternalLink href={AUDIO_DOCS_URL} className={`${touchTarget} text-sm text-primary hover:underline ${focusRing}`}>
                What is sent to the LLM provider
              </ExternalLink>
            </div>
          </div>

          {reviewer.audioEnabled && (
            <div>
              <label htmlFor="reviewerAudioPadding" className={labelBase}>
                Audio padding
              </label>
              <div className="flex items-center gap-3">
                <NumberInput
                  id="reviewerAudioPadding"
                  value={reviewer.audioPadding}
                  min={5}
                  max={60}
                  step={1}
                  fallback={30}
                  parse={(s) => parseInt(s, 10)}
                  onCommit={(v) => update('audioPadding', v)}
                />
                <span className="text-sm text-muted-foreground">seconds (5-60)</span>
              </div>
              <p className="mt-2 text-sm text-muted-foreground">
                Audio included before and after each reviewed ad.
              </p>
            </div>
          )}

          {IS_DEMO ? (
            <DemoExplainer title="Audio support test">
              The demo has no live providers to test. Run MinusPod to check whether your review model hears audio.
            </DemoExplainer>
          ) : (
            <div>
              <button
                type="button"
                disabled={testing || audioTestDisabled || !onTestAudio}
                onClick={handleTestAudio}
                className={`${btnBase} ${btnOutline}`}
              >
                {testing ? 'Testing...' : 'Test audio support'}
              </button>
              {audioTestDisabled && (
                <p className="mt-2 text-xs text-muted-foreground">Save your changes before testing.</p>
              )}
              {testError && (
                <p className="mt-2 text-sm text-destructive" role="alert" data-testid="reviewer-audio-test-error">{testError}</p>
              )}
              {probe && (
                <div className="mt-2 text-sm min-w-0 break-words" role="status" data-testid="reviewer-audio-probe" data-state={probe.state}>
                  <p className={probe.state === 'heard' ? 'text-success' : probe.state === 'untested' ? 'text-muted-foreground' : 'text-warning'}>
                    {audioProbeText(probe)}
                  </p>
                  {probe.message && <p className="mt-1 text-muted-foreground">{probe.message}</p>}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Pattern learning */}
        <div className="pt-6 border-t border-border space-y-4">
          <div>
            <label className="flex items-center gap-3 cursor-pointer">
              <ToggleSwitch
                checked={reviewer.updatePatterns}
                onChange={(v) => update('updatePatterns', v)}
                ariaLabel={reviewer.updatePatterns ? 'Pattern updates enabled' : 'Pattern updates disabled'}
              />
              <span className="text-sm font-medium text-foreground">
                Update patterns from reviewer adjustments
              </span>
            </label>
            <p className={`mt-2 text-sm text-muted-foreground ${underToggle}`}>
              Re-extracts the matching local pattern when the reviewer trims an ad past the threshold. AdSieve patterns are never changed.
            </p>
          </div>

          {reviewer.updatePatterns && (
            <div>
              <label htmlFor="minTrimThreshold" className={labelBase}>
                Minimum trim threshold
              </label>
              <div className="flex items-center gap-3">
                <NumberInput
                  id="minTrimThreshold"
                  value={reviewer.minTrimThreshold}
                  min={1}
                  max={120}
                  fallback={20}
                  onCommit={(v) => update('minTrimThreshold', v)}
                />
                <span className="text-sm text-muted-foreground">seconds (1-120)</span>
              </div>
              <p className="mt-2 text-sm text-muted-foreground">
                Smallest reviewer trim that re-extracts a pattern. Smaller edits leave it alone.
              </p>
            </div>
          )}
        </div>

        {/* Prompts */}
        <div className="pt-6 border-t border-border space-y-6">
          <PromptField
            id="reviewPrompt"
            label="Review prompt (confirm / adjust / reject)"
            value={reviewer.reviewPrompt}
            onChange={(v) => update('reviewPrompt', v)}
            helpText={
              <>
                Placeholders: <code>{'{sponsor_database}'}</code>, <code>{'{max_boundary_shift_seconds}'}</code>. Remove a placeholder to skip that injection.
              </>
            }
            onReset={onResetReviewPrompt}
            isDefault={reviewPromptIsDefault}
          />
          <PromptField
            id="reviewPromptOverride"
            label="Review override"
            value={reviewer.reviewPromptOverride}
            onChange={(v) => update('reviewPromptOverride', v)}
            rows={3}
            helpText={
              <>
                Optional. Appended to the review prompt at run time. Put <code>{'{override}'}</code> in a customized prompt above to change where it goes.
              </>
            }
          />

          <PromptField
            id="resurrectPrompt"
            label="Resurrect prompt (resurrect / reject)"
            value={reviewer.resurrectPrompt}
            onChange={(v) => update('resurrectPrompt', v)}
            helpText={
              <>
                Second-guesses validator rejections in the resurrection band. Placeholder: <code>{'{sponsor_database}'}</code>.
              </>
            }
            onReset={onResetResurrectPrompt}
            isDefault={resurrectPromptIsDefault}
          />
          <PromptField
            id="resurrectPromptOverride"
            label="Resurrect override"
            value={reviewer.resurrectPromptOverride}
            onChange={(v) => update('resurrectPromptOverride', v)}
            rows={3}
            helpText={
              <>
                Optional. Appended to the resurrect prompt at run time. Put <code>{'{override}'}</code> in a customized prompt above to change where it goes.
              </>
            }
          />

          <ConfirmResetButton
            label="Reset reviewer prompts to default"
            isPending={resetIsPending}
            onConfirm={onResetPrompts}
          />
        </div>
      </LlmGate>
    </CollapsibleSection>
  );
}

export default AdReviewerSection;
