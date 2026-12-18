import CollapsibleSection from '../../components/CollapsibleSection';
import { formatPercent } from '../../utils/format';
import ToggleSwitch from '../../components/ToggleSwitch';
import NumberInput from '../../components/NumberInput';
import { focusRing, labelBase, underToggle } from '../../components/fieldStyles';
import { subHeading, subCard } from '../../components/pageStyles';
import { LlmGate } from './LlmGate';
import { useLlmEnabled } from '../../hooks/useLlmEnabled';

interface AdDetectionSectionProps {
  minCutConfidence: number;
  onMinCutConfidenceChange: (value: number) => void;
  minContentBetweenAdsSeconds: number;
  adDetectionExcludeStartSeconds: number;
  onAdDetectionExcludeStartSecondsChange: (value: number) => void;
  maxAdDurationSeconds: number;
  onMaxAdDurationSecondsChange: (v: number) => void;
  maxAdDurationConfirmedSeconds: number;
  onMaxAdDurationConfirmedSecondsChange: (v: number) => void;
  maxLlmWindowAdSeconds: number;
  onMaxLlmWindowAdSecondsChange: (v: number) => void;
  maxUncorroboratedCutShare: number;
  onMaxUncorroboratedCutShareChange: (v: number) => void;
  onMinContentBetweenAdsSecondsChange: (value: number) => void;
  verificationMissHoldMinConfidence: number;
  onVerificationMissHoldMinConfidenceChange: (value: number) => void;
  verificationMissAutocutMinConfidence: number;
  onVerificationMissAutocutMinConfidenceChange: (value: number) => void;
  learningMinConfidence: number;
  onLearningMinConfidenceChange: (value: number) => void;
  learningMinConfidenceLong: number;
  onLearningMinConfidenceLongChange: (value: number) => void;
  learningMinPatternDuration: number;
  onLearningMinPatternDurationChange: (value: number) => void;
  learningMaxPatternDuration: number;
  onLearningMaxPatternDurationChange: (value: number) => void;
  differentialMeasuredCorrMax: number;
  onDifferentialMeasuredCorrMaxChange: (value: number) => void;
  differentialHoldMinSeconds: number;
  daiDifferentialOverridesKeep: boolean;
  onDifferentialHoldMinSecondsChange: (value: number) => void;
  onDaiDifferentialOverridesKeepChange: (value: boolean) => void;
  holdForReview: boolean;
  onHoldForReviewChange: (value: boolean) => void;
  spliceVetoEnabled: boolean;
  onSpliceVetoEnabledChange: (value: boolean) => void;
  audioAnalysisEnabled: boolean;
  onAudioAnalysisEnabledChange: (value: boolean) => void;
  spliceEvidenceEnabled: boolean;
  onSpliceEvidenceEnabledChange: (value: boolean) => void;
  transcriptDifferentialEnabled: boolean;
  onTranscriptDifferentialEnabledChange: (value: boolean) => void;
  vadGapCutSpeechlessAdjacent: boolean;
  onVadGapCutSpeechlessAdjacentChange: (value: boolean) => void;
}

// Same shape as AudioCueDetectionSection's numRow, adapted to this section's
// flat (non-nested) props: a labeled NumberInput with a lo-hi range hint and
// a description paragraph underneath.
function numRow(
  value: number, onChange: (v: number) => void,
  id: string, label: string, lo: number, hi: number, step: number, fallback: number, hint: string,
) {
  return (
    <div>
      <label htmlFor={id} className={labelBase}>{label}</label>
      <div className="flex items-center gap-3">
        <NumberInput
          id={id}
          value={value}
          min={lo}
          max={hi}
          step={step}
          fallback={fallback}
          onCommit={onChange}
        />
        <span className="text-sm text-muted-foreground">{hi <= 1 ? `${formatPercent(value)} (${formatPercent(lo)} to ${formatPercent(hi)})` : `${lo} to ${hi}`}</span>
      </div>
      <p className="mt-2 text-sm text-muted-foreground">{hint}</p>
    </div>
  );
}

function AdDetectionSection({
  minCutConfidence,
  onMinCutConfidenceChange,
  minContentBetweenAdsSeconds,
  adDetectionExcludeStartSeconds,
  onAdDetectionExcludeStartSecondsChange,
  maxAdDurationSeconds,
  onMaxAdDurationSecondsChange,
  maxAdDurationConfirmedSeconds,
  onMaxAdDurationConfirmedSecondsChange,
  maxLlmWindowAdSeconds,
  onMaxLlmWindowAdSecondsChange,
  maxUncorroboratedCutShare,
  onMaxUncorroboratedCutShareChange,
  onMinContentBetweenAdsSecondsChange,
  verificationMissHoldMinConfidence,
  onVerificationMissHoldMinConfidenceChange,
  verificationMissAutocutMinConfidence,
  onVerificationMissAutocutMinConfidenceChange,
  learningMinConfidence,
  onLearningMinConfidenceChange,
  learningMinConfidenceLong,
  onLearningMinConfidenceLongChange,
  learningMinPatternDuration,
  onLearningMinPatternDurationChange,
  learningMaxPatternDuration,
  onLearningMaxPatternDurationChange,
  differentialMeasuredCorrMax,
  onDifferentialMeasuredCorrMaxChange,
  differentialHoldMinSeconds,
  daiDifferentialOverridesKeep,
  onDifferentialHoldMinSecondsChange,
  onDaiDifferentialOverridesKeepChange,
  holdForReview,
  onHoldForReviewChange,
  spliceVetoEnabled,
  onSpliceVetoEnabledChange,
  audioAnalysisEnabled,
  onAudioAnalysisEnabledChange,
  spliceEvidenceEnabled,
  onSpliceEvidenceEnabledChange,
  transcriptDifferentialEnabled,
  onTranscriptDifferentialEnabledChange,
  vadGapCutSpeechlessAdjacent,
  onVadGapCutSpeechlessAdjacentChange,
}: AdDetectionSectionProps) {
  const llmEnabled = useLlmEnabled();
  return (
    <CollapsibleSection title="Ad detection">
      <div className="space-y-6">
        <div>
          <label htmlFor="minCutConfidence" className={labelBase}>
            Minimum confidence threshold: {formatPercent(minCutConfidence)}
          </label>
          <input
            type="range"
            id="minCutConfidence"
            min="0.50"
            max="0.95"
            step="0.05"
            value={minCutConfidence}
            onChange={(e) => onMinCutConfidenceChange(parseFloat(e.target.value))}
            className={`w-full h-2 pointer-coarse:h-11 max-sm:h-11 bg-transparent cursor-pointer accent-primary ${focusRing}`}
            aria-describedby="minCutConfidence-help"
          />
          <div className="flex justify-between text-xs text-muted-foreground mt-1">
            <span>More aggressive (50%)</span>
            <span>More conservative (95%)</span>
          </div>
          <p id="minCutConfidence-help" className="mt-3 text-sm text-muted-foreground">
            Confidence needed before an ad is removed. Lower values remove more, with more false positives.
          </p>
        </div>
        {numRow(
          adDetectionExcludeStartSeconds, onAdDetectionExcludeStartSecondsChange,
          'adDetectionExcludeStartSeconds', 'Ignore ads at episode start (seconds)',
          0, 600, 10, 0,
          'Markers beginning in this opening window are ignored by every detection pass. Set to 0 to disable.',
        )}
        <div>
          <label htmlFor="minContentBetweenAdsSeconds" className={labelBase}>
            Ad break filler gap threshold (s)
            {minContentBetweenAdsSeconds === 0 && (
              <span className="ml-2 text-xs text-muted-foreground font-normal">Disabled</span>
            )}
          </label>
          <NumberInput
            id="minContentBetweenAdsSeconds"
            value={minContentBetweenAdsSeconds}
            min={0}
            max={60}
            step={1}
            fallback={0}
            onCommit={onMinContentBetweenAdsSecondsChange}
            className="w-32"
            ariaDescribedBy="minContentBetweenAdsSeconds-help"
          />
          <p id="minContentBetweenAdsSeconds-help" className="mt-2 text-sm text-muted-foreground">
            Ads separated by less than this much speech merge into one cut. 0 disables.
          </p>
        </div>
        <div>
          <label htmlFor="maxAdDurationSeconds" className={labelBase}>
            Ad length needing a confirmed sponsor (s)
          </label>
          <NumberInput
            id="maxAdDurationSeconds"
            value={maxAdDurationSeconds}
            min={30}
            max={3600}
            step={10}
            fallback={300}
            onCommit={onMaxAdDurationSecondsChange}
            className="w-32"
            ariaDescribedBy="maxAdDurationSeconds-help"
          />
          <p id="maxAdDurationSeconds-help" className="mt-2 text-sm text-muted-foreground">
            Past this length an ad must name a recognized sponsor or score very high to be
            cut; anything else is held for review. Raise it on shows with long ad blocks.
          </p>
        </div>
        <div>
          <label htmlFor="maxAdDurationConfirmedSeconds" className={labelBase}>
            Longest ad to cut at all (s)
          </label>
          <NumberInput
            id="maxAdDurationConfirmedSeconds"
            value={maxAdDurationConfirmedSeconds}
            min={30}
            max={3600}
            step={10}
            fallback={900}
            onCommit={onMaxAdDurationConfirmedSecondsChange}
            className="w-32"
            ariaDescribedBy="maxAdDurationConfirmedSeconds-help"
          />
          <p id="maxAdDurationConfirmedSeconds-help" className="mt-2 text-sm text-muted-foreground">
            The hard ceiling. Even an ad with a confirmed sponsor is held rather than cut past this length.
          </p>
        </div>
        <LlmGate disabled={!llmEnabled} id="max-llm-window">
          <div>
            <label htmlFor="maxLlmWindowAdSeconds" className={labelBase}>
              Longest single LLM detection (seconds)
            </label>
            <NumberInput
              id="maxLlmWindowAdSeconds"
              value={maxLlmWindowAdSeconds}
              min={60}
              max={900}
              step={10}
              fallback={420}
              onCommit={onMaxLlmWindowAdSecondsChange}
              className="w-32"
              ariaDescribedBy="maxLlmWindowAdSeconds-help"
            />
            <p id="maxLlmWindowAdSeconds-help" className="mt-2 text-sm text-muted-foreground">
              An ad the model reports longer than this is discarded. A feed's max ad duration caps raise it for that feed.
            </p>
          </div>
        </LlmGate>
        <div>
          <label htmlFor="maxUncorroboratedCutShare" className={labelBase}>
            Cut share limit (% of episode)
          </label>
          <NumberInput
            id="maxUncorroboratedCutShare"
            value={maxUncorroboratedCutShare}
            min={0}
            max={100}
            step={5}
            fallback={50}
            onCommit={onMaxUncorroboratedCutShareChange}
            className="w-32"
            ariaDescribedBy="maxUncorroboratedCutShare-help"
          />
          <p id="maxUncorroboratedCutShare-help" className="mt-2 text-sm text-muted-foreground">
            Cuts with no supporting evidence are held for review when together they exceed this share. 0 disables.
          </p>
        </div>
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={holdForReview}
              onChange={onHoldForReviewChange}
              ariaLabel="Hold uncertain detections for review"
            />
            <span className="text-sm font-medium text-foreground">Hold uncertain detections for review</span>
          </label>
          <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
            Uncertain detections stay in the audio and wait in Ad review for approval. When off, they are listed as Not cut.
          </p>
        </div>
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={spliceVetoEnabled}
              onChange={onSpliceVetoEnabledChange}
              ariaLabel="Hold long cuts without splice evidence"
            />
            <span className="text-sm font-medium text-foreground">Hold long cuts without splice evidence</span>
          </label>
          <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
            A long cut found only in the transcript is held for review unless the audio shows an edit point at its edges.
          </p>
        </div>
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={audioAnalysisEnabled}
              onChange={onAudioAnalysisEnabledChange}
              ariaLabel="Run local audio analysis"
            />
            <span className="text-sm font-medium text-foreground">Run local audio analysis</span>
          </label>
          <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
            Off: boundaries rely on the transcript only, with no loudness, silence, cue or splice evidence. Saves CPU on small hosts.
          </p>
        </div>
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={spliceEvidenceEnabled}
              onChange={onSpliceEvidenceEnabledChange}
              ariaLabel="Collect splice evidence"
            />
            <span className="text-sm font-medium text-foreground">Collect splice evidence</span>
          </label>
          <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
            Off: long cuts are not held for missing edit points. Saves one full decode per episode.
          </p>
        </div>
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={transcriptDifferentialEnabled}
              onChange={onTranscriptDifferentialEnabledChange}
              ariaLabel="Compare with the publisher transcript"
            />
            <span className="text-sm font-medium text-foreground">Compare with the publisher transcript</span>
          </label>
          <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
            Flags speech missing from the publisher's linked transcript as a likely ad. Gaps no other stage confirms are held for review.
          </p>
        </div>
        <div>
          <label className="flex items-center gap-3 cursor-pointer">
            <ToggleSwitch
              checked={vadGapCutSpeechlessAdjacent}
              onChange={onVadGapCutSpeechlessAdjacentChange}
              ariaLabel="Cut speech-free gaps next to ads"
            />
            <span className="text-sm font-medium text-foreground">Cut speech-free gaps next to ads</span>
          </label>
          <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
            When a stretch with no speech, usually music, touches an ad, cut it with the ad. Off keeps it.
          </p>
        </div>

        <div className={`${subCard} p-3 space-y-3`}>
          <div>
            <h4 className={subHeading}>Verification pass</h4>
            <p className="text-xs text-muted-foreground mt-0.5">
              Ads pass 2 finds that pass 1 missed and that overlap no pass-1 marker.
            </p>
          </div>
          <div className="space-y-5">
            <LlmGate disabled={!llmEnabled} id="verification-miss" className="space-y-5">
              {numRow(
                verificationMissHoldMinConfidence, onVerificationMissHoldMinConfidenceChange,
                'verificationMissHoldMinConfidence', 'Hold floor', 0, 1, 0.05, 0.6,
                'A verification catch holds for review once it reaches this confidence. Below it, the catch is dropped.',
              )}

              <div>
                <label className="flex items-center gap-3 cursor-pointer">
                  <ToggleSwitch
                    checked={verificationMissAutocutMinConfidence > 0}
                    onChange={(checked) => onVerificationMissAutocutMinConfidenceChange(checked ? 0.5 : 0)}
                    ariaLabel="Enable verification autocut"
                  />
                  <span className="text-sm font-medium text-foreground">Autocut</span>
                </label>
                <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
                  Cuts a verification catch automatically at a set confidence instead of holding it for review.
                </p>
                {verificationMissAutocutMinConfidence > 0 && (
                  <div className={`${underToggle} mt-3`}>
                    {numRow(
                      verificationMissAutocutMinConfidence, onVerificationMissAutocutMinConfidenceChange,
                      'verificationMissAutocutMinConfidence', 'Autocut floor', 0.5, 1, 0.05, 0.5,
                      'Confidence a verification catch must reach to cut automatically.',
                    )}
                  </div>
                )}
              </div>
            </LlmGate>

            {numRow(
              learningMinConfidence, onLearningMinConfidenceChange,
              'learningMinConfidence', 'Pattern-learning floor', 0.5, 1, 0.05, 0.85,
              'Minimum confidence before a detection can teach the pattern matcher a new sponsor. Applies to ads up to 90 seconds long.',
            )}

            {numRow(
              learningMinConfidenceLong, onLearningMinConfidenceLongChange,
              'learningMinConfidenceLong', 'Pattern-learning floor, long ads', 0.5, 1, 0.05, 0.92,
              'Same floor for ads longer than 90 seconds. Higher because a long span is costlier to learn wrong.',
            )}

            {numRow(
              learningMinPatternDuration, onLearningMinPatternDurationChange,
              'learningMinPatternDuration', 'Learning minimum length (s)', 1, 600, 5, 15,
              'Below this, a detection is usually a fragment or a passing mention rather than an ad, so nothing is learned from it.',
            )}

            {numRow(
              learningMaxPatternDuration, onLearningMaxPatternDurationChange,
              'learningMaxPatternDuration', 'Learning maximum length (s)', 1, 1800, 30, 120,
              'A longer detection is split at its ad transitions and each read is learned separately. Raise this for feeds whose ad blocks run long.',
            )}
          </div>
        </div>

        <div className={`${subCard} p-3 space-y-3`}>
          <div>
            <h4 className={subHeading}>Differential detection</h4>
            <p className="text-xs text-muted-foreground mt-0.5">
              Compares two downloads of the same episode to find dynamically inserted ads.
            </p>
          </div>
          <div className="space-y-5">
            {numRow(
              differentialMeasuredCorrMax, onDifferentialMeasuredCorrMaxChange,
              'differentialMeasuredCorrMax', 'Correlation ceiling', 0, 1, 0.05, 0.6,
              'A cross-fetch region is a candidate only when its correlation is at or below this. Higher means the fetches match too closely.',
            )}

            <div>
              <label htmlFor="differentialHoldMinSeconds" className={labelBase}>
                Hold minimum length (s)
                {differentialHoldMinSeconds === 0 && (
                  <span className="ml-2 text-xs text-muted-foreground font-normal">Disabled</span>
                )}
              </label>
              <div className="flex items-center gap-3">
                <NumberInput
                  id="differentialHoldMinSeconds"
                  value={differentialHoldMinSeconds}
                  min={0}
                  max={120}
                  step={1}
                  fallback={10}
                  onCommit={onDifferentialHoldMinSecondsChange}
                />
                <span className="text-sm text-muted-foreground">0 to 120</span>
              </div>
              <p className="mt-2 text-sm text-muted-foreground">
                An uncorroborated differential candidate shorter than this is dropped, not held for review. 0 holds any length.
              </p>
            </div>

            <div>
              <label className="flex items-center gap-3 cursor-pointer">
                <ToggleSwitch
                  checked={daiDifferentialOverridesKeep}
                  onChange={onDaiDifferentialOverridesKeepChange}
                  ariaLabel="Cut inserted ads in kept categories"
                />
                <span className="text-sm font-medium text-foreground">Cut inserted ads in kept categories</span>
              </label>
              <p className={`${underToggle} mt-2 text-sm text-muted-foreground`}>
                Cuts dynamically inserted ads even when their category is Keep. Off lets category actions decide.
              </p>
            </div>
          </div>
        </div>
      </div>
    </CollapsibleSection>
  );
}

export default AdDetectionSection;
