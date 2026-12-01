import { useMemo, useState } from 'react';
import type { AdPattern, BundlePreview, PatternOverride, PatternOverrides, ShareTier } from '../api/patterns';
import {
  PATTERN_SOURCE_COMMUNITY,
  previewExportBundle,
} from '../api/patterns';
import { PatternExportEditRow } from './PatternExportEditRow';
import { getErrorMessage } from '../api/client';
import { Modal, dialogFooterBtn } from './Modal';
import CloseButton from './CloseButton';
import Checkbox from './Checkbox';
import { focusRing } from './fieldStyles';
import { btnBase, btnOutline, btnPrimary } from './buttonStyles';
import { apiUrl } from '../urlPrefix';
import { DemoDisabled } from './DemoDisabled';
import { Badge } from './Badge';

interface Props {
  open: boolean;
  patterns: AdPattern[];
  onClose: () => void;
}

type Destination = 'download' | 'community';

function PatternExportDialogImpl({ patterns, onClose }: Omit<Props, 'open'>) {
  const [destination, setDestination] = useState<Destination>('download');
  // Initial selection = every pattern in the current filter. The parent
  // remounts this component each open (see key= below), so useState
  // initializer runs fresh and stays in sync with the filter.
  const [selected, setSelected] = useState<Set<number>>(
    () => new Set(patterns.map((p) => p.id)),
  );
  const [includeDisabled, setIncludeDisabled] = useState(false);
  const [includeCorrections, setIncludeCorrections] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<BundlePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [patternOverrides, setPatternOverrides] = useState<PatternOverrides>({});
  const [expandedRowId, setExpandedRowId] = useState<number | null>(null);

  // Re-sharing community-sourced patterns just round-trips them; filter them
  // out of the eligible set. Local and imported are both eligible.
  const visiblePatterns = useMemo(
    () => destination === 'community'
      ? patterns.filter((p) => p.source !== PATTERN_SOURCE_COMMUNITY)
      : patterns,
    [patterns, destination],
  );

  const effectiveSelection = useMemo(() => {
    const visibleIds = new Set(visiblePatterns.map((p) => p.id));
    return new Set(Array.from(selected).filter((id) => visibleIds.has(id)));
  }, [selected, visiblePatterns]);

  const allSelected = useMemo(
    () => visiblePatterns.length > 0
      && visiblePatterns.every((p) => effectiveSelection.has(p.id)),
    [visiblePatterns, effectiveSelection],
  );

  function toggleAll() {
    if (allSelected) {
      const visibleIds = new Set(visiblePatterns.map((p) => p.id));
      setSelected((prev) => new Set(Array.from(prev).filter((id) => !visibleIds.has(id))));
    } else {
      setSelected((prev) => {
        const next = new Set(prev);
        for (const p of visiblePatterns) next.add(p.id);
        return next;
      });
    }
  }

  function toggleOne(id: number) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function handleClose() {
    if (busy) return;
    onClose();
  }

  function changeDestination(d: Destination) {
    setDestination(d);
    setPreview(null);
    setError(null);
    // Overrides only apply in community mode; switching destinations
    // resets the workflow surface, including any pending edits.
    setPatternOverrides({});
    setExpandedRowId(null);
  }

  function downloadSelected() {
    if (effectiveSelection.size === 0) return;
    const params = new URLSearchParams();
    params.set('ids', Array.from(effectiveSelection).join(','));
    if (includeDisabled) params.set('include_disabled', 'true');
    if (includeCorrections) params.set('include_corrections', 'true');
    const url = apiUrl(`/patterns/export?${params.toString()}`);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'minuspod-patterns.json';
    a.click();
    onClose();
  }

  function overridesForIds(ids: number[]): PatternOverrides | undefined {
    const idSet = new Set(ids);
    const scoped: PatternOverrides = {};
    for (const [k, v] of Object.entries(patternOverrides)) {
      const pid = Number(k);
      if (idSet.has(pid)) scoped[pid] = v;
    }
    return Object.keys(scoped).length > 0 ? scoped : undefined;
  }

  async function runPreview() {
    if (effectiveSelection.size === 0 || busy) return;
    setBusy(true);
    setError(null);
    try {
      const ids = Array.from(effectiveSelection);
      const result = await previewExportBundle(ids, overridesForIds(ids));
      setPreview(result);
    } catch (e) {
      setError(getErrorMessage(e, 'Check failed'));
    } finally {
      setBusy(false);
    }
  }

  const totalEligible = visiblePatterns.length;

  return (
    <Modal
      ariaLabel="Export patterns"
      onClose={handleClose}
      closeOnBackdrop
      panelClassName="w-full max-w-2xl max-h-[80vh] flex flex-col text-card-foreground"
    >
      <div className="p-6 pb-3 border-b border-border flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold mb-1">Export patterns</h2>
          <p className="text-sm text-muted-foreground">
            Pick the patterns, then choose to download them or check them for sharing.
          </p>
        </div>
        <CloseButton onClick={handleClose} label="Close dialog" />
      </div>

      <div className="px-6 py-3 border-b border-border space-y-2 text-sm">
        <label className="flex items-start gap-2 cursor-pointer pointer-coarse:min-h-11">
          <input
            type="radio"
            name="export-destination"
            checked={destination === 'download'}
            onChange={() => changeDestination('download')}
            className={`mt-0.5 accent-primary ${focusRing}`}
          />
          <span>
            <span className="font-medium">Download as JSON</span>
            <span className="block text-xs text-muted-foreground">
              One bundle file you can import into another MinusPod instance.
            </span>
          </span>
        </label>
        <label className="flex items-start gap-2 cursor-pointer pointer-coarse:min-h-11">
          <input
            type="radio"
            name="export-destination"
            checked={destination === 'community'}
            onChange={() => changeDestination('community')}
            className={`mt-0.5 accent-primary ${focusRing}`}
          />
          <span>
            <span className="font-medium">Check readiness</span>
            <span className="block text-xs text-muted-foreground">
              See which patterns pass the quality gates for sharing. Nothing is exported or sent. Community patterns are excluded.
            </span>
          </span>
        </label>
      </div>

      {destination === 'community' && preview && (
        <CommunityPreview
          preview={preview}
          sponsors={new Map(patterns.map((p) => [p.id, p.sponsor]))}
          onBack={() => setPreview(null)}
          onClose={handleClose}
        />
      )}

      {(destination === 'download' || !preview) && (
        <>
          <div className="px-6 py-2 border-b border-border flex items-center justify-between text-sm">
            <Checkbox
              checked={allSelected}
              onChange={toggleAll}
              label={allSelected ? 'Deselect all' : 'Select all'}
              labelClassName=""
            />
            <span className="text-xs text-muted-foreground">
              {effectiveSelection.size} of {totalEligible} selected
            </span>
          </div>

          <div className="flex-1 overflow-y-auto p-3">
            {visiblePatterns.length === 0 && (
              <p className="text-sm text-muted-foreground text-center py-8">
                {destination === 'community'
                  ? 'Nothing to check. Only local or imported patterns can be shared.'
                  : 'No patterns match the current filters.'}
              </p>
            )}
            <ul className="space-y-1">
              {visiblePatterns.map((p) => (
                <li key={p.id}>
                  <label htmlFor={`pattern-export-${p.id}`} className="flex items-start gap-2 px-2 py-1.5 rounded hover:bg-accent/50 cursor-pointer">
                    <Checkbox
                      id={`pattern-export-${p.id}`}
                      checked={effectiveSelection.has(p.id)}
                      onChange={() => toggleOne(p.id)}
                      className="mt-0.5"
                      ariaLabel={`Select pattern ${p.id}`}
                    />
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2 text-sm">
                        <span className="font-mono text-xs text-muted-foreground">#{p.id}</span>
                        <span className="font-medium">{p.sponsor || '(unknown sponsor)'}</span>
                        <span className="text-xs text-muted-foreground">[{p.scope}]</span>
                        {p.source === PATTERN_SOURCE_COMMUNITY && (
                          <span className="text-xs text-c-teal">community</span>
                        )}
                        {patternOverrides[p.id] && destination === 'community' && (
                          <span className="text-xs text-warning">override</span>
                        )}
                      </div>
                      {p.text_template && (
                        <div className="text-xs text-muted-foreground truncate">
                          {p.text_template.substring(0, 100)}...
                        </div>
                      )}
                    </div>
                    {destination === 'community' && (
                      <button
                        type="button"
                        className={`shrink-0 ${btnBase} ${btnOutline}`}
                        onClick={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          setExpandedRowId((prev) => (prev === p.id ? null : p.id));
                        }}
                      >
                        {expandedRowId === p.id ? 'Close' : 'Edit'}
                      </button>
                    )}
                  </label>
                  {destination === 'community' && expandedRowId === p.id && (
                    <PatternExportEditRow
                      patternId={p.id}
                      baseSponsor={p.sponsor || ''}
                      baseAliases={[]}
                      baseTags={[]}
                      override={patternOverrides[p.id]}
                      onChange={(next: PatternOverride | undefined) => {
                        // Any edit invalidates the last check; it must re-run against the new override map.
                        setPreview(null);
                        setPatternOverrides((prev) => {
                          const copy = { ...prev };
                          if (next) copy[p.id] = next;
                          else delete copy[p.id];
                          return copy;
                        });
                      }}
                    />
                  )}
                </li>
              ))}
            </ul>
          </div>

          <div className="p-6 pt-3 border-t border-border space-y-3">
            {destination === 'download' && (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
                <Checkbox
                  checked={includeDisabled}
                  onChange={setIncludeDisabled}
                  label="Include disabled patterns"
                  labelClassName=""
                />
                <Checkbox
                  checked={includeCorrections}
                  onChange={setIncludeCorrections}
                  label="Include correction history"
                  labelClassName=""
                />
              </div>
            )}

            {error && (
              <p className="text-sm text-destructive">{error}</p>
            )}

            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={handleClose}
                disabled={busy}
                className={`${dialogFooterBtn} ${btnOutline}`}
              >
                Cancel
              </button>
              {destination === 'download' ? (
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={downloadSelected}
                    disabled={effectiveSelection.size === 0}
                    className={`${dialogFooterBtn} ${btnPrimary}`}
                  >
                    Export {effectiveSelection.size} pattern{effectiveSelection.size === 1 ? '' : 's'}
                  </button>
                </DemoDisabled>
              ) : (
                <DemoDisabled>
                  <button
                    type="button"
                    onClick={runPreview}
                    disabled={effectiveSelection.size === 0 || busy}
                    className={`${dialogFooterBtn} ${btnPrimary}`}
                  >
                    {busy ? 'Checking...' : 'Check readiness'}
                  </button>
                </DemoDisabled>
              )}
            </div>
          </div>
        </>
      )}
    </Modal>
  );
}

const TIER_LABEL: Record<ShareTier, string> = {
  all: 'All', network: 'Network', ad_platform: 'Ad platform', show: 'Show',
};

// Narrowest tier as a badge, then the wider ones the pattern could also use, on the row's one meta line.
function TierLabel({ tier }: { tier: BundlePreview['tiers'][number] | undefined }) {
  if (!tier) return null;
  const wider = tier.allowed.filter((t) => t !== tier.narrowest);
  return (
    <>
      <Badge tone="secondary" title={`Shared at the ${TIER_LABEL[tier.narrowest]} tier`}>
        {TIER_LABEL[tier.narrowest]}
      </Badge>
      {wider.length > 0 && (
        <span className="text-xs text-muted-foreground">also {wider.map((t) => TIER_LABEL[t]).join(', ')}</span>
      )}
    </>
  );
}

function CommunityPreview({
  preview, sponsors, onBack, onClose,
}: {
  preview: BundlePreview;
  sponsors: Map<number, string | null>;
  onBack: () => void;
  onClose: () => void;
}) {
  const { ready_count, warning_count, rejected_count, rejected, warnings, omitted_count, omitted_reasons } = preview;
  const tierById = new Map((preview.tiers ?? []).map((t) => [t.id, t]));
  const warned = new Set(warnings.map((w) => w.id));
  const clean = preview.ready.filter((id) => !warned.has(id));
  const leftOut = [
    omitted_reasons.disabled > 0 && `${omitted_reasons.disabled} disabled`,
    omitted_reasons.unused > 0 && `${omitted_reasons.unused} not matched recently`,
  ].filter(Boolean).join(', ');
  return (
    <>
      <div className="px-6 py-3 border-b border-border text-sm">
        <p>
          <span className="font-medium">{ready_count}</span> ready
          {warning_count > 0 && <> ({warning_count} with warnings)</>},{' '}
          <span className="font-medium">{rejected_count}</span> rejected
          {omitted_count > 0 && <>, {omitted_count} left out: {leftOut}</>}.
        </p>
      </div>
      <div className="flex-1 overflow-y-auto p-3 space-y-3">
        {warnings.length === 0 && rejected.length === 0 && clean.length === 0 && (
          <p className="text-sm text-muted-foreground text-center py-8">
            {ready_count > 0
              ? (omitted_count > 0 ? 'All checked patterns are ready.' : 'All selected patterns are ready.')
              : 'No selected pattern could be checked.'}
          </p>
        )}
        {clean.length > 0 && (
          <details open className="text-sm">
            <summary className={`cursor-pointer font-medium mb-2 ${focusRing}`}>
              Ready ({clean.length})
            </summary>
            <ul className="space-y-2 pl-3">
              {clean.map((id) => (
                <li key={id} className="border-l-2 border-success pl-2">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-mono text-xs text-muted-foreground">#{id}</span>
                    <span className="font-medium min-w-0 break-words">{sponsors.get(id) || '(unknown sponsor)'}</span>
                    <TierLabel tier={tierById.get(id)} />
                  </div>
                </li>
              ))}
            </ul>
          </details>
        )}
        {warnings.length > 0 && (
          <details open className="text-sm">
            <summary className={`cursor-pointer font-medium mb-2 ${focusRing}`}>
              Ready with warnings ({warnings.length})
            </summary>
            <ul className="space-y-2 pl-3">
              {warnings.map((w) => (
                <li key={w.id} className="border-l-2 border-warning pl-2">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-mono text-xs text-muted-foreground">#{w.id}</span>
                    <span className="font-medium">{w.sponsor || '(unknown sponsor)'}</span>
                    <TierLabel tier={tierById.get(w.id)} />
                  </div>
                  <ul className="text-xs text-muted-foreground list-disc pl-5">
                    {w.warnings.map((item) => <li key={item.code}>{item.message}</li>)}
                  </ul>
                </li>
              ))}
            </ul>
          </details>
        )}
        {rejected.length > 0 && (
          <details open className="text-sm">
            <summary className={`cursor-pointer font-medium mb-2 ${focusRing}`}>
              Rejected patterns ({rejected.length})
            </summary>
            <ul className="space-y-2 pl-3">
              {rejected.map((r) => (
                <li key={r.id} className="border-l-2 border-destructive pl-2">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-xs text-muted-foreground">#{r.id}</span>
                    <span className="font-medium">{r.sponsor || '(unknown sponsor)'}</span>
                  </div>
                  <ul className="text-xs text-muted-foreground list-disc pl-5">
                    {r.reasons.map((reason, i) => <li key={i}>{reason}</li>)}
                  </ul>
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
      <div className="p-6 pt-3 border-t border-border flex justify-end gap-2">
        <button
          type="button"
          onClick={onBack}
          className={`${dialogFooterBtn} ${btnOutline}`}
        >
          Back
        </button>
        <button
          type="button"
          onClick={onClose}
          className={`${dialogFooterBtn} ${btnPrimary}`}
        >
          Close
        </button>
      </div>
    </>
  );
}

export function PatternExportDialog({ open, patterns, onClose }: Props) {
  if (!open) return null;
  return <PatternExportDialogImpl patterns={patterns} onClose={onClose} />;
}
