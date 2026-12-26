import { useEffect, useRef, type RefObject } from 'react';
import { syncListening } from '../api/listening';
import type { ListeningProgress } from '../api/types';
import { IS_DEMO } from '../demo/flag';

type Resumable = Pick<ListeningProgress, 'positionSeconds' | 'durationSeconds' | 'played' | 'changedAt'>;

export interface ListeningTarget {
  slug: string;
  episodeId: string;
  // The server's stored entry from the episode detail payload.
  stored?: ListeningProgress | null;
}

export const DEVICE_ID_KEY = 'minuspod.deviceId';
export const SAVE_INTERVAL_MS = 30_000;
export const NEAR_END_SECONDS = 30;
const MOVED_SECONDS = 1;

let memoryDeviceId: string | null = null;
const SAVED_HERE_LIMIT = 50;
// What this device last saved per episode, stamped with server time so it compares with the stored entry's changedAt.
export const savedHere = new Map<string, Resumable>();

export function rememberSaved(key: string, entry: Resumable): void {
  savedHere.delete(key);
  savedHere.set(key, entry);
  if (savedHere.size > SAVED_HERE_LIMIT) savedHere.delete(savedHere.keys().next().value as string);
}

// randomUUID needs a secure context, so plain HTTP installs fall back to a random hex id.
export function getDeviceId(): string {
  try {
    const stored = localStorage.getItem(DEVICE_ID_KEY);
    if (stored) return stored;
  } catch { /* storage blocked: keep the id in memory */ }
  memoryDeviceId ??= crypto.randomUUID?.() ?? Math.random().toString(16).slice(2, 18).padEnd(16, '0');
  try { localStorage.setItem(DEVICE_ID_KEY, memoryDeviceId); } catch { /* memory only */ }
  return memoryDeviceId;
}

// Where to resume: 0 for a played episode or one stored within 30 s of its end.
export function resumePosition(entry: Resumable | null | undefined, duration: number): number {
  if (!entry || entry.played) return 0;
  const length = duration > 0 ? duration : (entry.durationSeconds ?? 0);
  if (length > 0 && entry.positionSeconds >= length - NEAR_END_SECONDS) return 0;
  return entry.positionSeconds;
}

export function useListeningProgress(audioRef: RefObject<HTMLAudioElement | null>, target: ListeningTarget | undefined) {
  const slug = target?.slug;
  const episodeId = target?.episodeId;
  const storedRef = useRef(target?.stored);
  useEffect(() => { storedRef.current = target?.stored; }, [target?.stored]);

  useEffect(() => {
    const audio = audioRef.current;
    if (IS_DEMO || !audio || !slug || !episodeId) return;
    const key = `${slug}/${episodeId}`;
    let resumed = false;
    let started = false;
    let lastSaved: { position: number; played: boolean } | null = null;
    let timer: ReturnType<typeof setInterval> | undefined;

    const resume = () => {
      if (resumed || audio.readyState < 1) return;
      resumed = true;
      if (audio.currentTime > MOVED_SECONDS) return;
      const stored = storedRef.current;
      const local = savedHere.get(key);
      const entry = local && (!stored || local.changedAt >= stored.changedAt) ? local : stored;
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
        since: 0,
        pull: false,
        progress: [{ slug, episodeId, positionSeconds: position, durationSeconds: duration, played, changedAt: now }],
      }, keepalive).then((response) => {
        rememberSaved(key, { positionSeconds: position, durationSeconds: duration ?? null, played, changedAt: response.serverTime });
      }).catch(() => { lastSaved = null; });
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
    resume();

    return () => {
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
