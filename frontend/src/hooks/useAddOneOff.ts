import { useMutation } from '@tanstack/react-query';
import { addOneOff, YouTubeDisabledError } from '../api/youtube';

interface Callbacks {
  onSuccess: (result: Awaited<ReturnType<typeof addOneOff>>) => void;
  onError?: (err: unknown) => void;
}

export function useAddOneOff({ onSuccess, onError }: Callbacks) {
  const mutation = useMutation({
    mutationFn: (url: string) => addOneOff(url),
    onSuccess,
    onError,
  });
  return { mutation, rejectedAsDisabled: mutation.error instanceof YouTubeDisabledError };
}
