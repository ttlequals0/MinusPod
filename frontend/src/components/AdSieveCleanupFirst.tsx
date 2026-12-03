import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  approveCleanupSuggestion, getPatternCleanupStatus, getPatternCleanupSuggestions, patternCleanupQueryKey,
  rejectCleanupSuggestion, runPatternCleanup,
} from '../api/patternCleanup';
import { ADSIEVE_POLL_MS } from '../api/community';
import { getErrorMessage } from '../api/client';
import { SuggestionCard } from './SuggestionCard';
import { DemoDisabled } from './DemoDisabled';
import { useLlmEnabled } from '../hooks/useLlmEnabled';
import { btnBase, btnOutline, btnPrimary } from './buttonStyles';
import { plural } from '../utils/format';

const SUGGESTION_LIMIT = 200;

interface Props {
  ids: number[];
  // Called once the operator is done with the suggestions, so the readiness check runs on the new text.
  onDone: () => void;
}

// Optional pass before submitting: the cleanup model reviews exactly these patterns and the operator decides each suggestion.
export function AdSieveCleanupFirst({ ids, onDone }: Props) {
  const llmEnabled = useLlmEnabled();
  const queryClient = useQueryClient();
  const [started, setStarted] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const start = useMutation({
    mutationFn: () => runPatternCleanup(false, ids),
    onSuccess: () => { setStarted(true); setNotice(null); },
    onError: (err) => setNotice(getErrorMessage(err, 'Could not start the cleanup review.')),
  });

  const { data: status } = useQuery({
    queryKey: [...patternCleanupQueryKey, 'selection-status'],
    queryFn: getPatternCleanupStatus,
    enabled: started,
    refetchInterval: (query) => (query.state.data?.inProgress === false ? false : ADSIEVE_POLL_MS),
  });
  const finished = started && status?.inProgress === false;
  const failed = finished && status?.lastSummary?.status === 'failed';

  const { data: suggestions } = useQuery({
    queryKey: [...patternCleanupQueryKey, 'selection-suggestions', ids.join(',')],
    queryFn: () => getPatternCleanupSuggestions({ status: 'pending', limit: SUGGESTION_LIMIT }),
    enabled: finished && !failed,
  });
  const mine = (suggestions ?? []).filter((s) => ids.includes(s.patternId));

  const decide = useMutation({
    mutationFn: ({ id, action }: { id: number; action: 'approve' | 'reject' }) =>
      (action === 'approve' ? approveCleanupSuggestion : rejectCleanupSuggestion)(id),
    onSuccess: () => {
      setNotice(null);
      queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey });
      queryClient.invalidateQueries({ queryKey: ['patterns'] });
    },
    onError: (err) => {
      setNotice(getErrorMessage(err, 'Could not apply the suggestion.'));
      queryClient.invalidateQueries({ queryKey: patternCleanupQueryKey });
    },
  });

  if (!llmEnabled) return null;
  if (!started) {
    return (
      <div className="space-y-1">
        <DemoDisabled>
          <button type="button" className={`${btnBase} ${btnOutline}`} disabled={ids.length === 0 || start.isPending}
            onClick={() => start.mutate()}>
            {start.isPending ? 'Starting...' : 'Review with cleanup first'}
          </button>
        </DemoDisabled>
        <p className="text-xs text-muted-foreground">
          Your cleanup model reads these patterns and suggests trims. You approve each one before anything is sent.
        </p>
        {notice && <p className="text-xs text-destructive" role="alert">{notice}</p>}
      </div>
    );
  }
  return (
    <div className="space-y-2" aria-live="polite">
      {!finished && <p className="text-sm text-muted-foreground" role="status">Reviewing with your cleanup model</p>}
      {failed && <p className="text-sm text-destructive" role="alert">{status?.lastSummary?.error ?? 'The cleanup review failed.'}</p>}
      {finished && !failed && mine.length === 0 && (
        <p className="text-sm text-muted-foreground" role="status">No changes suggested for these patterns.</p>
      )}
      {mine.length > 0 && (
        <>
          <p className="text-sm">{plural(mine.length, 'suggestion')} to decide.</p>
          <div role="list" className="space-y-2 max-h-64 overflow-y-auto">
            {mine.map((s) => (
              <SuggestionCard key={s.id} s={s} selected={false} busy={decide.isPending}
                onAction={(action) => { if (action !== 'undo') decide.mutate({ id: s.id, action }); }} />
            ))}
          </div>
        </>
      )}
      {notice && <p className="text-xs text-destructive" role="alert">{notice}</p>}
      {finished && (
        <button type="button" className={`${btnBase} ${btnPrimary}`} onClick={() => { setStarted(false); onDone(); }}>
          Check again with the new text
        </button>
      )}
    </div>
  );
}
