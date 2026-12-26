import { useEffect, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { LLM_PROVIDER_LABELS, type LlmProvider, type LlmStatus, type PodpingCheck, type SystemStatus } from '../api/types';
import { getSystemStatus, requestPodpingCheck } from '../api/settings';
import { formatDateTime, formatElapsed, formatTimeAgo, plural } from '../utils/format';
import ChevronCaret from './ChevronCaret';
import { FAILOVER_TARGETS, FAILOVER_TARGET_LABELS, type FailoverTargetName } from '../api/failover';
import { btnBase, btnSecondary, touchTarget } from './buttonStyles';
import { focusRing } from './fieldStyles';
import { badgeBase, countPill, tint } from './badgeStyles';
import { subCard } from './pageStyles';
import { RetryHoldButton } from './AdSieveWriteNotice';
import FeedProblems, { useFeedProblems } from './FeedProblems';
import { STATE_TEXT, type StateText } from '../utils/culvertStatusText';

const NODE_STALE_MS = 10 * 60 * 1000;

type Health = 'healthy' | 'warning' | 'critical';

const PILL: Record<Health, string> = {
  healthy: tint.success,
  warning: tint.warning,
  critical: tint.destructive,
};
const DOT: Record<Health | 'neutral', string> = {
  healthy: 'bg-success',
  warning: 'bg-warning',
  critical: 'bg-destructive',
  neutral: 'bg-muted-foreground/40',
};
const LABEL: Record<Health, string> = {
  healthy: 'Healthy',
  warning: 'Warning',
  critical: 'Critical',
};

function checking(check?: PodpingCheck): boolean {
  return check?.status === 'pending' || check?.status === 'running';
}

function nodeFresh(node: NonNullable<SystemStatus['podping']>['nodes'][number], now: number): boolean {
  if (node.consecutiveFailures > 0 || !node.lastSuccessAt) return false;
  const lastSuccess = Date.parse(node.lastSuccessAt);
  return Number.isFinite(lastSuccess) && now - lastSuccess <= NODE_STALE_MS;
}

function podpingHealth(p: SystemStatus['podping'], now = Date.now()): Health | 'neutral' {
  if (!p) return 'neutral';
  if (!p.listenerEnabled) return p.check?.status === 'error' ? 'warning' : 'neutral';
  if (p.allNodesDown) return 'critical';
  if (p.check?.status === 'error') return 'warning';
  const active = p.nodes.find((node) => node.active);
  if (!active) {
    const observed = p.nodes.some((node) =>
      node.lastSuccessAt || node.consecutiveFailures > 0 || node.outcome,
    );
    return observed ? 'warning' : 'neutral';
  }
  if (!nodeFresh(active, now)) return 'warning';
  return p.nodes.some((node) => node !== active && nodeFresh(node, now)) ? 'healthy' : 'warning';
}

function failedOver(status: SystemStatus): FailoverTargetName[] {
  const targets = status.failover?.targets;
  return targets ? FAILOVER_TARGETS.filter((name) => targets[name]?.active) : [];
}

// An open breaker blocks every call, and a failed last call is the newest word on the provider.
function llmHealth(llm: LlmStatus | undefined): Health | 'neutral' {
  if (!llm?.configured) return 'neutral';
  if (llm.breaker && llm.breaker.state !== 'closed') return 'warning';
  if (!llm.lastCall) return 'neutral';
  return llm.lastCall.outcome === 'failure' ? 'warning' : 'healthy';
}

const CULVERT_TONE: Partial<Record<StateText['tone'], Health>> = {
  success: 'healthy',
  warning: 'warning',
  destructive: 'critical',
};

function culvertHealth(c: SystemStatus['culvert']): Health | 'neutral' {
  if (!c?.enabled || c.status.state === 'disabled') return 'neutral';
  return CULVERT_TONE[STATE_TEXT[c.status.state].tone] ?? 'neutral';
}

function culvertProblem(c: SystemStatus['culvert']): boolean {
  const health = culvertHealth(c);
  return (health === 'warning' || health === 'critical') && c?.status.state !== 'reconnecting';
}

// Single rollup across the health signals: transcriber down or every Podping
// node down is critical; a degraded refresh, a partial Podping outage, a
// failed last transcription, an open LLM breaker or failed last LLM call, any
// target on failover, or a Culvert problem that is not a passing reconnect is a warning (remote feeds fail, the instance works).
export function rollupHealth(status: SystemStatus): Health {
  const t = status.transcriber;
  const p = status.podping;
  const f = status.feedRefresh;
  const podping = podpingHealth(p);
  if (t?.available === false || podping === 'critical') return 'critical';
  if (f?.outageDegraded || podping === 'warning' || t?.lastOutcome?.status === 'failed'
      || failedOver(status).length > 0
      || llmHealth(status.llm) === 'warning'
      || culvertProblem(status.culvert)) {
    return 'warning';
  }
  return 'healthy';
}

// One box for plain rows and disclosure toggles, so every row lines up.
const ROW = 'flex items-start gap-2 text-sm py-1.5 pointer-coarse:py-3 pointer-coarse:min-h-11';

function Row({ tone, label, detail }: { tone: Health | 'neutral'; label: string; detail?: string }) {
  return (
    <div className={ROW}>
      <span className={`mt-1.5 w-2 h-2 rounded-full shrink-0 ${DOT[tone]}`} aria-hidden="true" />
      <div className="min-w-0">
        <span className="text-foreground">{label}</span>
        {detail && <span className="text-muted-foreground"> {detail}</span>}
      </div>
    </div>
  );
}

function TranscriberRow({ t }: { t: NonNullable<SystemStatus['transcriber']> }) {
  const device = t.device ?? 'unknown';
  const state = t.available ? 'available' : 'unavailable';
  let detail = `${t.backend} (${device}), ${state}`;
  if (t.lastOutcome?.status) {
    const at = t.lastOutcome.observedAt ? ` at ${formatDateTime(t.lastOutcome.observedAt)}` : '';
    detail += `; last ${t.lastOutcome.status}${at}`;
  }
  // A failed last transcription is what the rollup escalates on, so the row
  // has to carry the same warning.
  const tone: Health = !t.available
    ? 'critical'
    : t.lastOutcome?.status === 'failed' ? 'warning' : 'healthy';
  return (
    <>
      <Row tone={tone} label="Transcriber" detail={detail} />
      {!t.available && t.reason && <p className="pl-4 text-xs text-muted-foreground break-words">{t.reason}</p>}
    </>
  );
}

function CulvertRow({ c }: { c: NonNullable<SystemStatus['culvert']> }) {
  const state = c.status.state;
  if (!c.enabled || state === 'disabled') return null;
  const text = STATE_TEXT[state];
  return (
    <>
      <Row tone={culvertHealth(c)} label="Culvert" detail={text.label} />
      <p className="pl-4 text-xs text-muted-foreground break-words">{text.message}</p>
    </>
  );
}

function LlmRow({ llm }: { llm: LlmStatus }) {
  const tone = llmHealth(llm);
  let detail: string;
  if (!llm.configured) {
    detail = 'not configured';
  } else {
    const name = LLM_PROVIDER_LABELS[llm.provider as LlmProvider] ?? llm.provider ?? 'Unknown provider';
    const parts = [llm.model ? `${name}, ${llm.model}` : name];
    const call = llm.lastCall;
    if (!call) parts.push('no calls yet');
    else if (call.outcome === 'success') parts.push(`last call succeeded ${formatTimeAgo(call.at)}`);
    else parts.push(`last call failed ${formatTimeAgo(call.at)}${call.errorClass ? ` (${call.errorClass})` : ''}`);
    if (llm.breaker && llm.breaker.state !== 'closed') {
      const retry = llm.breaker.retryAfterSeconds;
      parts.push(`circuit breaker ${llm.breaker.state === 'open' ? 'open' : 'testing'}${retry != null ? `, retry in ${formatElapsed(retry)}` : ''}`);
    }
    detail = parts.join(', ');
  }
  const reviewer = llm.reviewer.enabled
    ? 'Ad reviewer: on'
    : llm.reviewer.recommended ? 'Ad reviewer: off. Turning it on is recommended.' : 'Ad reviewer: off';
  return (
    <>
      <Row tone={tone} label="LLM provider" detail={detail} />
      {llm.configured && <p className="pl-4 text-xs text-muted-foreground">{reviewer}</p>}
    </>
  );
}

const DETAIL_BOX = 'min-w-0 ml-4 mt-1 mb-2 space-y-2 border-l border-border pl-3';

// A health row that opens a detail box; `actions` sit beside the toggle.
function Disclosure({ id, label, dot, name, detail, actions, children }: {
  id: string; label: string; dot: string; name: string; detail: string; actions?: ReactNode; children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const toggle = (
    <button
      type="button"
      onClick={() => setOpen((v) => !v)}
      aria-expanded={open}
      aria-controls={id}
      aria-label={label}
      className={`min-w-[7rem] flex-1 text-left ${ROW} ${focusRing}`}
    >
      <span className={`mt-1.5 w-2 h-2 rounded-full shrink-0 ${dot}`} aria-hidden="true" />
      <span className="min-w-0">
        <span className="text-foreground">{name}</span>
        <span className="text-muted-foreground"> {detail}</span>
      </span>
      <ChevronCaret expanded={open} className="w-4 h-4 mt-0.5 shrink-0" />
    </button>
  );
  return (
    <div>
      {actions ? <div className="flex flex-wrap items-start gap-2">{toggle}{actions}</div> : toggle}
      {open && <div id={id} className={DETAIL_BOX}>{children}</div>}
    </div>
  );
}

function PodpingRow({ p }: { p: NonNullable<SystemStatus['podping']> }) {
  const queryClient = useQueryClient();
  const [now, setNow] = useState(() => Date.now());
  const [submitting, setSubmitting] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const check = p.check;
  const isChecking = submitting || checking(check);
  const tone = podpingHealth(p, now);
  const nodeState = (node: NonNullable<SystemStatus['podping']>['nodes'][number]) => {
    if (node.consecutiveFailures > 0) {
      if (node.outcome === 'invalid_response') {
        return {
          label: node.httpStatus ? `Invalid response (HTTP ${node.httpStatus})` : 'Invalid response',
          tone: 'warning' as const,
        };
      }
      return {
        label: node.httpStatus ? `HTTP ${node.httpStatus}` : 'Unreachable',
        tone: 'warning' as const,
      };
    }
    if (!node.lastSuccessAt) return { label: 'Not checked', tone: 'neutral' as const };
    const label = node.httpStatus ? `HTTP ${node.httpStatus}` : 'Healthy';
    if (!nodeFresh(node, now)) {
      return { label, tone: 'neutral' as const };
    }
    return { label, tone: 'healthy' as const };
  };
  const healthy = p.nodes.filter((node) => nodeState(node).tone === 'healthy').length;
  let detail: string;
  if (isChecking) {
    detail = 'checking nodes';
  } else if (!p.listenerEnabled) {
    detail = check?.status === 'completed'
      && typeof check.healthyNodes === 'number' && typeof check.totalNodes === 'number'
      ? `${check.healthyNodes}/${check.totalNodes} nodes healthy`
      : 'listener disabled';
  } else {
    detail = p.allNodesDown
      ? `all ${p.nodes.length} nodes down`
      : `${healthy}/${p.nodes.length} nodes healthy`;
  }
  if (p.listenerEnabled && p.degradedSince) {
    detail += `; degraded since ${formatDateTime(p.degradedSince)}`;
  }
  if (p.listenerEnabled && p.allNodesDown) detail += '; RSS polling remains independent';
  return (
    <Disclosure
      id="podping-node-details"
      label="Podping details"
      dot={DOT[tone]}
      name="Podping"
      detail={detail}
      actions={(
        <button
          type="button"
          disabled={isChecking}
          onClick={async () => {
            setRequestError(null);
            setSubmitting(true);
            try {
              const result = await requestPodpingCheck();
              queryClient.setQueryData<SystemStatus>(['status'], (current) => current?.podping
                ? { ...current, podping: { ...current.podping, check: result } }
                : current);
              void queryClient.invalidateQueries({ queryKey: ['status'] });
            } catch (error) {
              setRequestError(error instanceof Error ? error.message : 'Check could not start.');
            } finally {
              setSubmitting(false);
            }
          }}
          className={`${touchTarget} shrink-0 p-0 ${focusRing} disabled:opacity-50`}
        >
          <span className={`${btnBase} ${btnSecondary}`}>
            {isChecking ? 'Checking...' : 'Check now'}
          </span>
        </button>
      )}
    >
      {p.nodes.map((node) => {
        const state = nodeState(node);
        return (
          <div key={node.node} className="min-w-0 max-w-full flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${DOT[state.tone]}`} aria-hidden="true" />
            <span className="font-medium text-foreground break-all">{node.node}</span>
            {node.active && <span className={`${badgeBase} ${tint.primary}`}>Active</span>}
            <span className={`${badgeBase} ${state.tone === 'healthy' ? tint.success : state.tone === 'warning' ? tint.warning : 'bg-muted text-muted-foreground'}`}>
              {state.label}
            </span>
            {node.lastSuccessAt && (
              <span className="text-muted-foreground">Last seen {formatDateTime(node.lastSuccessAt)}</span>
            )}
          </div>
        );
      })}
      {(requestError || check?.status === 'error') && (
        <div role="alert" className="text-xs text-destructive">
          {requestError || check?.message || 'Could not run check.'}
        </div>
      )}
    </Disclosure>
  );
}

function FeedRefreshRow({ f }: { f: NonNullable<SystemStatus['feedRefresh']> }) {
  if (f.outageDegraded) {
    const retry = f.nextRetryAt ? `; retry ${formatDateTime(f.nextRetryAt)}` : '';
    return (
      <Row tone="warning" label="Feed refresh"
        detail={`degraded, ${f.outageAffectedCount} feed(s) affected${retry}`} />
    );
  }
  const last = formatDateTime(f.lastSuccessfulRefreshAt ?? null);
  return <Row tone="healthy" label="Feed refresh" detail={`healthy; last success ${last}`} />;
}

function FailoverRow({ status }: { status: SystemStatus }) {
  const active = failedOver(status);
  const detail = active.length > 0
    ? `${active.map((name) => FAILOVER_TARGET_LABELS[name]).join(', ')} on failover`
    : 'All providers on their own config';
  return <Row tone={active.length > 0 ? 'warning' : 'healthy'} label="Failover" detail={detail} />;
}

// Not part of rollupHealth: a pattern server outage never degrades the instance.
function PatternServerRow({ p }: { p: NonNullable<SystemStatus['patternServer']> }) {
  const mode = p.mode === 'contribute' ? 'receiving and contributing' : 'receiving';
  const paused = p.contractCompatible === false;
  const attention = paused ? 'sending paused' : p.holdUntil ? 'rate limited' : p.reachable === false ? 'not reachable' : null;
  const lines: string[] = [];
  if (p.reachable !== null && p.reachable !== undefined) {
    const when = p.checkedAt ? `, checked ${formatDateTime(p.checkedAt)}` : '';
    const why = !p.reachable && p.reachableDetail ? `: ${p.reachableDetail}` : '';
    lines.push(`${p.reachable ? 'Reachable' : 'Not reachable'}${when}${why}`);
  } else {
    lines.push('Not checked yet');
  }
  if (p.lastSuccessAt) {
    lines.push(`Last sync ${formatDateTime(p.lastSuccessAt)}${p.lastChanged != null ? `, ${plural(p.lastChanged, 'pattern')} changed` : ''}`);
  }
  if (p.mode === 'contribute' && p.outboxCount > 0) lines.push(`${p.outboxCount} waiting to send`);
  if (p.holdUntil) lines.push(`Rate limited, votes and submissions resume ${formatDateTime(p.holdUntil)}`);
  if (paused) lines.push('Submitting and voting paused, the server uses a different API version');
  const tone = p.reachable === false || p.holdUntil || paused ? 'warning' : p.reachable ? 'healthy' : 'neutral';
  return (
    <Disclosure
      id="adsieve-details"
      label="AdSieve details"
      dot={DOT[tone]}
      name="AdSieve"
      detail={attention ? `${mode}; ${attention}` : mode}
    >
      {lines.map((line) => (
        <div key={line} className="text-xs text-muted-foreground break-words">{line}</div>
      ))}
      {p.holdUntil && <div className="mt-1 flex flex-wrap items-center gap-2"><RetryHoldButton /></div>}
    </Disclosure>
  );
}

const PROBE_REFETCH_MS = 60_000;

// sectionVisible: the host section is expanded. Only an open panel asks the server to check AdSieve.
function SystemHealthPanel({ status, sectionVisible }: { status: SystemStatus; sectionVisible: boolean }) {
  const [open, setOpen] = useState(false);
  const problemCount = useFeedProblems().data?.count ?? 0;
  const probe = useQuery({
    queryKey: ['status-probe'],
    queryFn: () => getSystemStatus({ probe: true }),
    enabled: open && sectionVisible && !!status.patternServer,
    refetchInterval: PROBE_REFETCH_MS,
  });
  const patternServer = (open && sectionVisible ? probe.data?.patternServer : null) ?? status.patternServer;
  if (!status.transcriber && !status.podping && !status.feedRefresh && !status.failover && !status.patternServer && !status.culvert && !status.llm) return null;
  const overall = rollupHealth(status);
  return (
    <div className={`${subCard} mt-4`}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className={`w-full flex items-center justify-between gap-2 min-h-[44px] px-3 py-2 ${focusRing}`}
      >
        <span className="flex items-center gap-2">
          <span className="text-sm font-medium text-foreground">System health</span>
          <span className={`${badgeBase} ${PILL[overall]}`}>
            {LABEL[overall]}
          </span>
          {problemCount > 0 && (
            <span className={`${countPill} ${tint.warning}`} title="Feeds that keep failing to refresh"
              aria-label={`${problemCount} failing ${problemCount === 1 ? 'feed' : 'feeds'}`}>
              {problemCount}
            </span>
          )}
        </span>
        <ChevronCaret expanded={open} />
      </button>
      {open && (
        <div className="px-3 pb-3 pt-1 border-t border-border">
          {status.transcriber && <TranscriberRow t={status.transcriber} />}
          {status.podping && <PodpingRow p={status.podping} />}
          {status.feedRefresh && <FeedRefreshRow f={status.feedRefresh} />}
          {status.failover && <FailoverRow status={status} />}
          {patternServer && <PatternServerRow p={patternServer} />}
          {status.culvert && <CulvertRow c={status.culvert} />}
          {status.llm && <LlmRow llm={status.llm} />}
          <FeedProblems />
        </div>
      )}
    </div>
  );
}

export default SystemHealthPanel;
