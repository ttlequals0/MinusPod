import { useId, useState } from 'react';
import { Link } from 'react-router';
import { Plus } from 'lucide-react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { addOneOff, YouTubeDisabledError } from '../../api/youtube';
import { getErrorMessage } from '../../api/client';
import { focusRing, inputBase, invalidField } from '../../components/fieldStyles';
import { btnBase, btnPrimary } from '../../components/buttonStyles';
import { rowLabelTop } from './OverrideRows';
import { IS_DEMO } from '../../demo/flag';
import YouTubeOffNotice from '../../components/YouTubeOffNotice';

function AddOneOffRow({ slug, youtubeOff, pending = false, title }: { slug: string; youtubeOff: boolean; pending?: boolean; title?: string }) {
  const queryClient = useQueryClient();
  const [link, setLink] = useState('');
  const fieldId = useId();
  const mutation = useMutation({
    mutationFn: (url: string) => addOneOff(url),
    onSuccess: () => {
      setLink('');
      queryClient.invalidateQueries({ queryKey: ['episodes', slug] });
      queryClient.invalidateQueries({ queryKey: ['feed', slug] });
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
    },
    onError: (err) => {
      if (err instanceof YouTubeDisabledError) queryClient.invalidateQueries({ queryKey: ['youtubeSettings'] });
    },
  });
  const url = link.trim();
  const disabled = IS_DEMO || youtubeOff || pending || mutation.isPending;
  const failedDisabled = !IS_DEMO && mutation.error instanceof YouTubeDisabledError;
  const showOffNotice = !IS_DEMO && (youtubeOff || failedDisabled);
  const error = mutation.error && !showOffNotice ? getErrorMessage(mutation.error, 'Could not add this video.') : null;

  return (
    <form
      className="flex flex-col sm:flex-row sm:items-start gap-2 sm:gap-3 text-sm"
      title={title}
      onSubmit={(e) => { e.preventDefault(); if (!disabled && url) mutation.mutate(url); }}
    >
      <label htmlFor={fieldId} className={rowLabelTop}>Add a YouTube link</label>
      <div className="flex flex-col gap-1 flex-1 min-w-0">
        <div className="flex flex-col min-[480px]:flex-row gap-2">
          <input
            id={fieldId}
            type="text"
            inputMode="url"
            autoCapitalize="none"
            spellCheck={false}
            value={link}
            onChange={(e) => { setLink(e.target.value); mutation.reset(); }}
            disabled={disabled}
            placeholder="https://www.youtube.com/watch?v=..."
            aria-invalid={!!error}
            aria-describedby={[showOffNotice ? `${fieldId}-off` : '', error ? `${fieldId}-error` : ''].filter(Boolean).join(' ') || undefined}
            className={`${inputBase} ${invalidField} flex-1 min-w-0`}
          />
          <button type="submit" disabled={disabled || !url} className={`${btnBase} ${btnPrimary}`}>
            <Plus className="w-4 h-4" aria-hidden="true" />
            {mutation.isPending ? 'Adding video...' : 'Add video'}
          </button>
        </div>
        {IS_DEMO && (
          <p role="note" className="text-xs text-muted-foreground">Adding videos is disabled in the demo.</p>
        )}
        {showOffNotice && (
          <YouTubeOffNotice
            id={`${fieldId}-off`}
            role={failedDisabled ? 'alert' : undefined}
            className={failedDisabled ? 'text-xs text-destructive' : 'text-xs text-muted-foreground'}
          />
        )}
        {error && <p id={`${fieldId}-error`} role="alert" className="text-xs text-destructive">{error}</p>}
        {mutation.data && (
          <p role="status" className="text-sm text-muted-foreground">
            {mutation.data.created ? 'Episode added.' : 'Already in this feed.'}{' '}
            <Link className={`text-primary underline ${focusRing}`} to={`/feeds/${slug}/episodes/${mutation.data.episode.id}`}>Open episode</Link>
          </p>
        )}
      </div>
    </form>
  );
}

export default AddOneOffRow;
