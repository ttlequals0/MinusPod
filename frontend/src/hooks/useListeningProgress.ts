import { useEffect, type RefObject } from 'react';
import { getEpisodeListening, syncListening } from '../api/listening';
import { ApiError } from '../api/client';
import type { ListeningProgress } from '../api/types';
import { IS_DEMO } from '../demo/flag';

export interface ListeningTarget {
  slug: string;
  episodeId: string;
}

export const DEVICE_ID_KEY = 'minuspod.deviceId';
export const SAVE_INTERVAL_MS = 30_000;
export const NEAR_END_SECONDS = 30;
const MOVED_SECONDS = 1;

let memoryDeviceId: string | null = null;
let syncCursor = 0;

export function getDeviceId(): string {
  try {
    const stored = localStorage.getItem(DEVICE_ID_KEY);
    if (stored) return stored;
    const made = crypto.randomUUID();
    localStorage.setItem(DEVICE_ID_KEY, made);
    return made;
  } catch {
    memoryDeviceId ??= Math.random().toString(16).slice(2, 18).padEnd(16, '0');
    return memoryDeviceId;
  }
}

// Where to resume: 0 for a played episode or one stored within 30 s of its end.
export function resumePosition(entry: ListeningProgress | null, duration: number): number {
  if (!entry || entry.played) return 0;
  const length = duration > 0 ? duration : (entry.durationSeconds ?? 0);
  if (length > 0 && entry.positionSeconds >= length - NEAR_END_SECONDS) return 0;
  return entry.positionSeconds;
}

export function useListeningProgress(audioRef: RefObject<HTMLAudioElement | null>, target: ListeningTarget | undefined) {
  const slug = target?.slug;
  const episodeId = target?.episodeId;

  useEffect(() => {
    const audio = audioRef.current;
    if (IS_DEMO || !audio || !slug || !episodeId) return;
    const ctrl = new AbortController();
    let entry: ListeningProgress | null | undefined;
    let resumed = false;
    let started = false;
    let lastSaved: { position: number; played: boolean } | null = null;
    let timer: ReturnType<typeof setInterval> | undefined;

    const resume = () => {
      if (resumed || entry === undefined || audio.readyState < 1) return;
      resumed = true;
      if (audio.currentTime > MOVED_SECONDS) return;
      const at = resumePosition(entry, Number.isFinite(audio.duration) ? audio.duration : 0);
      if (at > 0) audio.currentTime = at;
    };

    const save = (keepalive: boolean, played = false) => {
      if (!started) return;
      const position = audio.currentTime;
      if (lastSaved && lastSaved.position === position && lastSaved.played === played) return;
      lastSaved = { position, played };
      const now = Date.now();
      const duration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : undefined;
      syncListening({
        deviceId: getDeviceId(),
        clientTime: now,
        since: syncCursor,
        progress: [{ slug, episodeId, positionSeconds: position, durationSeconds: duration, played, changedAt: now }],
      }, keepalive).then((res) => { syncCursor = res.cursor; }).catch(() => { lastSaved = null; });
    };

    const stopTimer = () => { clearInterval(timer); timer = undefined; };
    const onPlay = () => {
      started = true;
      stopTimer();
      timer = setInterval(() => save(false), SAVE_INTERVAL_MS);
    };
    // Playback ending fires pause before ended; ended saves the played mark.
    const onPause = () => { stopTimer(); if (!audio.ended) save(false); };
    const onEnded = () => { stopTimer(); save(false, true); };
    const onHide = () => { if (document.visibilityState === 'hidden') save(true); };
    const onPageHide = () => save(true);

    audio.addEventListener('loadedmetadata', resume);
    audio.addEventListener('play', onPlay);
    audio.addEventListener('pause', onPause);
    audio.addEventListener('ended', onEnded);
    document.addEventListener('visibilitychange', onHide);
    window.addEventListener('pagehide', onPageHide);

    getEpisodeListening(slug, episodeId, ctrl.signal)
      .then((found) => { entry = found; resume(); })
      .catch((err) => {
        if (ctrl.signal.aborted || !(err instanceof ApiError) || err.status !== 404) return;
        entry = null;
        resume();
      });

    return () => {
      ctrl.abort();
      stopTimer();
      save(true);
      audio.removeEventListener('loadedmetadata', resume);
      audio.removeEventListener('play', onPlay);
      audio.removeEventListener('pause', onPause);
      audio.removeEventListener('ended', onEnded);
      document.removeEventListener('visibilitychange', onHide);
      window.removeEventListener('pagehide', onPageHide);
    };
  }, [audioRef, slug, episodeId]);
}
