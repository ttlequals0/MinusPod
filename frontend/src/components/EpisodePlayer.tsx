import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import {
  ChevronDown, ChevronLeft, ChevronRight, Gauge, Pause, Play, RotateCcw, RotateCw, Scissors, Volume2, VolumeX,
} from 'lucide-react';
import { SKIP_BACK_SECONDS, SKIP_FORWARD_SECONDS, formatRate, useEpisodePlayer } from '../hooks/useEpisodePlayer';
import { useListeningProgress, type ListeningTarget } from '../hooks/useListeningProgress';
import { useOutsideClick } from '../hooks/useOutsideClick';
import { formatElapsed, formatTimestamp } from '../utils/format';
import { badgeBase, tint } from './badgeStyles';
import { btnBase, btnGhost, btnPrimary, btnSecondary, touchTarget } from './buttonStyles';
import { focusRing } from './fieldStyles';
import { DEMO_AUDIO_TOOLTIP } from '../demo/copy';
import { DemoDisabled } from './DemoDisabled';

interface EpisodePlayerProps {
  src: string | null;
  chaptersPath?: string;
  listening?: ListeningTarget;
  timeSaved?: number;
  originalDuration?: number;
  // Invoked when play is pressed with no audio yet (src null): lets a caller
  // start on-demand processing and swap a real src in.
  onPlayEmpty?: () => void;
  // Bumped by the caller when a pending play should (re)start after src arrives.
  playSignal?: number;
  // Growing stream: when playback consumes everything emitted so far, reload
  // from the last position (the server serves the grown file with Range)
  // instead of reporting the media ended.
  live?: boolean;
  // Projected final length of the cut (original minus ads found so far): the
  // progress bar scales against this while the stream grows, instead of the
  // audio element's current (emitted-so-far) duration.
  projectedDuration?: number;
}

const ghostBtn = `${btnBase} ${btnGhost} ${touchTarget} sm:min-h-8 touch-manipulation`;
const skipBtn = `${ghostBtn} h-11 w-11 shrink-0 px-0`;
const skipIcon = 'h-8 w-8';
const skipNum = 'absolute inset-0 flex items-center justify-center text-[10px] font-semibold leading-none tabular-nums';
const LIVE_ERROR_MAX_RETRIES = 5;
const LIVE_ERROR_BASE_DELAY_MS = 1000;
const LIVE_ERROR_MAX_DELAY_MS = 16000;

function RetryNote({ message, label, onRetry }: { message: string; label: string; onRetry: () => void }) {
  return (
    <div role="alert" className="mt-3 flex flex-wrap items-center justify-between gap-2 text-sm">
      <p className="text-destructive">{message}</p>
      <button type="button" onClick={onRetry} className={`${btnBase} ${btnSecondary}`}>{label}</button>
    </div>
  );
}

export default function EpisodePlayer({ src, chaptersPath, listening, timeSaved, originalDuration, onPlayEmpty, playSignal, live, projectedDuration }: EpisodePlayerProps) {
  const audioRef = useRef<HTMLAudioElement>(null);
  const chapterMenuRef = useRef<HTMLDivElement>(null);
  const chapterTriggerRef = useRef<HTMLButtonElement>(null);
  const [chaptersOpen, setChaptersOpen] = useState(false);
  const [blockedPlaySignal, setBlockedPlaySignal] = useState<number | null>(null);
  const p = useEpisodePlayer(audioRef, chaptersPath, live);
  const { reportError } = p;
  const progress = useListeningProgress(audioRef, src === null ? undefined : listening);
  const hasChapters = p.chapters.length > 0;
  const noAudio = src === null;
  const autoplayBlocked = blockedPlaySignal !== null && blockedPlaySignal === playSignal && !noAudio && !p.playing && !p.error;
  const liveActiveRef = useRef(false);
  const liveCtl = useRef<{ epoch: number; cancel?: () => void; resetRetries?: () => void }>({ epoch: 0 });
  // While live, the scrubber scale is the projected final cut length, not the
  // bytes emitted so far; the native audio duration only covers what arrived.
  const displayDuration = live && projectedDuration && projectedDuration > (p.duration || 0)
    ? projectedDuration
    : p.duration;
  const canSeek = !noAudio && p.duration > 0 && !p.error;
  const progressPct = displayDuration > 0 ? Math.min(Math.max(p.time / displayDuration, 0), 1) * 100 : 0;

  useOutsideClick(chapterMenuRef, chaptersOpen, () => setChaptersOpen(false));
  useEffect(() => {
    if (!chaptersOpen) return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setChaptersOpen(false);
        chapterTriggerRef.current?.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [chaptersOpen]);

  const ticks = useMemo(
    () => (p.duration > 0 ? p.chapters.map((c, i) => ({ c, i })).filter(({ c }) => c.startTime > 0).map(({ c, i }) => ({ key: `${c.startTime}-${i}`, left: Math.min(c.startTime / p.duration, 1) * 100 })) : []),
    [p.chapters, p.duration],
  );
  // Live: refresh metadata when seeking past the buffered range; epoch and cancel guards drop superseded seeks.
  const seekLive = (target: number) => {
    const a = audioRef.current;
    if (!a) {
      p.seek(target);
      return;
    }
    const ctl = liveCtl.current;
    ctl.epoch += 1;
    const myEpoch = ctl.epoch;
    ctl.cancel?.();
    ctl.cancel = undefined;
    const knownEnd = a.seekable.length ? a.seekable.end(a.seekable.length - 1) : (a.duration || 0);
    if (target <= knownEnd - 0.25) {
      p.seek(target);
      return;
    }
    const wasActive = liveActiveRef.current || !a.paused;
    const refreshed = new URL(a.src, window.location.href);
    refreshed.searchParams.set('t', String(Date.now()));
    a.src = refreshed.toString();
    const seekTo = () => {
      ctl.cancel = undefined;
      if (ctl.epoch !== myEpoch) return;
      a.currentTime = Number.isFinite(a.duration) && a.duration > 0
        ? Math.max(0, Math.min(target, Math.max(0, a.duration - 0.1)))
        : Math.max(0, target);
      if (wasActive) {
        liveActiveRef.current = true;
        a.play()?.catch(() => undefined);
      }
    };
    a.addEventListener('loadedmetadata', seekTo, { once: true });
    ctl.cancel = () => {
      a.removeEventListener('loadedmetadata', seekTo);
    };
    a.load();
  };

  const endScrub = () => {
    if (!p.scrubbing) return;
    if (live) seekLive(p.time);
    else p.seek(p.time);
    p.setScrubTime(null);
  };

  const handlePlay = () => {
    setBlockedPlaySignal(null);
    if (noAudio && onPlayEmpty) {
      onPlayEmpty();
      return;
    }
    if (live) liveCtl.current.resetRetries?.();
    p.toggle();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.defaultPrevented || e.repeat || e.nativeEvent.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    const target = e.target as HTMLElement;
    if (target.isContentEditable || target.closest('button, input, select, textarea')) return;
    if (e.key === ' ') handlePlay();
    else if (e.key === 'ArrowLeft' && canSeek) {
      if (live) seekLive(p.time - SKIP_BACK_SECONDS);
      else p.skip(-SKIP_BACK_SECONDS);
    } else if (e.key === 'ArrowRight' && canSeek) {
      if (live) seekLive(p.time + SKIP_FORWARD_SECONDS);
      else p.skip(SKIP_FORWARD_SECONDS);
    } else return;
    e.preventDefault();
  };

  // Start playback once src arrives after onPlayEmpty; surface a quiet prompt if autoplay is blocked.
  useEffect(() => {
    if (!playSignal || src === null) return;
    const a = audioRef.current;
    if (!a) return;
    liveActiveRef.current = true;
    a.play()?.catch((err) => {
      liveActiveRef.current = false;
      if (err?.name === 'AbortError') return;
      if (err?.name === 'NotAllowedError') {
        setBlockedPlaySignal(playSignal);
        return;
      }
      reportError();
    });
  }, [playSignal, src, reportError]);

  // Live catch-up and bounded reconnect with exponential backoff while playback is active.
  useEffect(() => {
    const ctl = liveCtl.current;
    if (!live || noAudio) {
      liveActiveRef.current = false;
      ctl.epoch += 1;
      ctl.cancel?.();
      ctl.cancel = undefined;
      ctl.resetRetries = undefined;
      return;
    }
    const a = audioRef.current;
    if (!a) return;
    let lastEnd = 0;
    let errorRetries = 0;
    let reloading = false;
    ctl.resetRetries = () => { errorRetries = 0; };

    const scheduleReconnect = (wait: number) => {
      ctl.cancel?.();
      const myEpoch = ctl.epoch;
      const at = Math.max(0, a.currentTime - 0.3);
      let seekListener: (() => void) | null = null;
      const resume = () => {
        if (ctl.epoch !== myEpoch) return;
        reloading = true;
        seekListener = () => {
          reloading = false;
          seekListener = null;
          ctl.cancel = undefined;
          if (ctl.epoch !== myEpoch) return;
          const maxPos = Number.isFinite(a.duration) && a.duration > 0 ? Math.max(0, a.duration - 0.1) : at;
          a.currentTime = Math.max(0, Math.min(at, maxPos));
          if (liveActiveRef.current) a.play()?.catch(() => undefined);
        };
        a.addEventListener('loadedmetadata', seekListener, { once: true });
        ctl.cancel = () => {
          reloading = false;
          if (seekListener) {
            a.removeEventListener('loadedmetadata', seekListener);
            seekListener = null;
          }
        };
        a.load();
      };
      const timer = window.setTimeout(resume, wait);
      ctl.cancel = () => {
        window.clearTimeout(timer);
        reloading = false;
        if (seekListener) {
          a.removeEventListener('loadedmetadata', seekListener);
          seekListener = null;
        }
      };
    };

    const onPlay = () => { liveActiveRef.current = true; };
    const onPlaying = () => {
      liveActiveRef.current = true;
      errorRetries = 0;
      reloading = false;
    };
    const onPause = () => {
      if (!a.ended && !reloading) liveActiveRef.current = false;
    };
    const onEnded = () => {
      if (!liveActiveRef.current) return;
      errorRetries = 0;
      const now = Date.now();
      const wait = now - lastEnd < 8000 ? 2500 : 0;
      lastEnd = now;
      scheduleReconnect(wait);
    };
    const onError = () => {
      reloading = false;
      if (!liveActiveRef.current) {
        reportError();
        return;
      }
      if (errorRetries >= LIVE_ERROR_MAX_RETRIES) {
        liveActiveRef.current = false;
        reportError();
        return;
      }
      const wait = Math.min(LIVE_ERROR_BASE_DELAY_MS * (2 ** errorRetries), LIVE_ERROR_MAX_DELAY_MS);
      errorRetries += 1;
      scheduleReconnect(wait);
    };

    a.addEventListener('play', onPlay);
    a.addEventListener('playing', onPlaying);
    a.addEventListener('pause', onPause);
    a.addEventListener('ended', onEnded);
    a.addEventListener('error', onError);
    return () => {
      ctl.epoch += 1;
      ctl.cancel?.();
      ctl.cancel = undefined;
      ctl.resetRetries = undefined;
      a.removeEventListener('play', onPlay);
      a.removeEventListener('playing', onPlaying);
      a.removeEventListener('pause', onPause);
      a.removeEventListener('ended', onEnded);
      a.removeEventListener('error', onError);
    };
  }, [live, noAudio, reportError]);

  const playButton = (
    <button
      type="button"
      aria-label={p.playing ? 'Pause' : 'Play'}
      disabled={noAudio && !onPlayEmpty}
      onClick={handlePlay}
      className={`${btnBase} ${btnPrimary} touch-manipulation h-14 w-14 min-h-14 min-w-14 rounded-full shadow-sm`}
    >
      {p.playing ? (
        <Pause className="h-6 w-6 fill-current" aria-hidden="true" />
      ) : (
        <Play className="h-6 w-6 translate-x-0.5 fill-current" aria-hidden="true" />
      )}
    </button>
  );

  return (
    <div
      role="group"
      aria-label="Episode player"
      tabIndex={0}
      onKeyDown={onKeyDown}
      className={`@container rounded-xl p-3 sm:p-4 ${focusRing}`}
    >
      {!noAudio && <audio ref={audioRef} src={src} preload="metadata" {...p.audioProps} />}

      {((timeSaved != null && timeSaved > 0) || (progress.played && progress.resumedAt === 0)) && (
        <div className={`flex flex-wrap items-center justify-center gap-2 ${hasChapters ? 'mb-2' : 'mb-1'}`}>
          {timeSaved != null && timeSaved > 0 && (
            <span
              data-testid="player-time-saved"
              className={`${badgeBase} ${tint.success} gap-1.5`}
              title={
                originalDuration && originalDuration > 0
                  ? `Cut from ${formatTimestamp(originalDuration)} original audio`
                  : undefined
              }
            >
              <Scissors className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span>{formatElapsed(timeSaved)} of ads removed</span>
            </span>
          )}
          {progress.played && progress.resumedAt === 0 && (
            <span data-testid="player-played" className={`${badgeBase} ${tint.neutral}`}>
              Played
            </span>
          )}
        </div>
      )}

      {hasChapters && (
        <div ref={chapterMenuRef} className="relative z-20 flex items-center gap-1 rounded-lg px-1 py-0.5">
          <button type="button" aria-label="Previous chapter" disabled={!canSeek || p.prevTarget === null} onClick={() => p.prevTarget !== null && p.seek(p.prevTarget)} className={ghostBtn}>
            <ChevronLeft className="h-5 w-5" aria-hidden="true" />
          </button>
          <button
            ref={chapterTriggerRef}
            type="button"
            disabled={!canSeek}
            aria-expanded={chaptersOpen}
            title={p.chapterTitle || 'Chapters'}
            onClick={() => setChaptersOpen((open) => !open)}
            className={`${ghostBtn} min-w-0 flex-1 justify-center gap-1.5 px-2 text-center font-medium text-foreground`}
          >
            {p.chapterIndex >= 0 ? (
              <>
                <span aria-hidden="true" className="shrink-0 rounded bg-secondary px-1.5 py-0.5 text-[11px] font-semibold leading-none tabular-nums text-muted-foreground">
                  {p.chapterIndex + 1}/{p.chapters.length}
                </span>
                <span className="min-w-0 truncate text-sm font-medium text-foreground">{p.chapterTitle}</span>
              </>
            ) : (
              <span className="text-xs font-medium text-muted-foreground">
                {p.chapters.length} {p.chapters.length === 1 ? 'chapter' : 'chapters'}
              </span>
            )}
            <ChevronDown
              className={`h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform motion-reduce:transition-none ${chaptersOpen ? 'rotate-180' : ''}`}
              aria-hidden="true"
            />
          </button>
          <button type="button" aria-label="Next chapter" disabled={!canSeek || p.nextTarget === null} onClick={() => p.nextTarget !== null && p.seek(p.nextTarget)} className={ghostBtn}>
            <ChevronRight className="h-5 w-5" aria-hidden="true" />
          </button>
          {chaptersOpen && canSeek && (
            <ul
              aria-label="Chapters"
              className="absolute inset-x-0 top-full z-40 mt-1 max-h-60 overflow-y-auto rounded-md border border-border bg-card py-1 shadow-lg"
            >
              {p.chapters.map((c, idx) => {
                const active = idx === p.chapterIndex;
                return (
                  <li key={`${c.startTime}-${idx}`}>
                    <button
                      type="button"
                      aria-current={active ? 'true' : undefined}
                      onClick={() => {
                        p.seek(c.startTime);
                        setChaptersOpen(false);
                        chapterTriggerRef.current?.focus();
                      }}
                      className={`flex w-full items-center justify-between gap-3 px-3 py-2 text-left text-sm hover:bg-accent ${
                        active ? 'bg-primary/10 font-semibold text-foreground' : 'text-muted-foreground'
                      } ${focusRing}`}
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <span className="w-5 shrink-0 text-xs tabular-nums text-muted-foreground">{idx + 1}.</span>
                        <span className="min-w-0 truncate text-foreground">{c.title}</span>
                      </span>
                      <span className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
                        {formatTimestamp(c.startTime)}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      )}

      <div className="mt-1 grid grid-cols-[1fr_auto] items-center gap-x-2.5 @min-[18rem]:grid-cols-[auto_minmax(0,1fr)_auto]">
        <span className="col-start-1 row-start-2 text-xs font-medium tabular-nums text-muted-foreground @min-[18rem]:row-start-1">
          {formatTimestamp(p.time)}
        </span>
        <div className="group/scrub relative col-span-2 row-start-1 flex h-11 items-center @min-[18rem]:col-span-1 @min-[18rem]:col-start-2">
          <input
            type="range"
            aria-label="Seek"
            aria-valuetext={`${formatTimestamp(p.time)} of ${formatTimestamp(displayDuration || p.duration)}`}
            min={0}
            max={displayDuration || 0}
            step={1}
            value={Math.min(p.time, displayDuration || 0)}
            disabled={!canSeek}
            onChange={(e) => {
              const v = Number(e.target.value);
              p.setScrubTime(v);
            }}
            onPointerUp={endScrub}
            onPointerCancel={() => p.setScrubTime(null)}
            onKeyUp={endScrub}
            onBlur={endScrub}
            className={`peer absolute inset-0 z-10 m-0 h-11 w-full cursor-pointer touch-manipulation opacity-0 disabled:cursor-default ${focusRing} rounded`}
          />
          <div
            aria-hidden="true"
            className="pointer-events-none relative mx-1.5 h-2 w-full rounded-full bg-secondary peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-card"
          >
            <div
              className="absolute inset-y-0 left-0 rounded-full bg-primary"
              style={{ width: `${progressPct}%` }}
            />
            {ticks.map((t) => (
              <span
                key={t.key}
                className="absolute top-1/2 h-3 w-0.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-foreground/50 ring-1 ring-card"
                style={{ left: `${t.left}%` }}
              />
            ))}
            <span
              className={`absolute top-1/2 h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full bg-primary ring-2 ring-card shadow-sm transition-transform motion-reduce:transition-none ${
                canSeek ? 'group-hover/scrub:scale-110' : 'opacity-40'
              }`}
              style={{ left: `${progressPct}%` }}
            />
          </div>
        </div>
        <span className="col-start-2 row-start-2 justify-self-end text-xs font-medium tabular-nums text-muted-foreground @min-[18rem]:col-start-3 @min-[18rem]:row-start-1">
          {displayDuration > 0 ? `-${formatTimestamp(Math.max(0, displayDuration - p.time))}` : '-'}
        </span>
      </div>

      <div className="mt-2 grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-y-1">
        <div className="col-start-2 row-start-1 flex items-center gap-3">
          <button type="button" aria-label={`Back ${SKIP_BACK_SECONDS} seconds`} disabled={!canSeek} onClick={() => (live ? seekLive(p.time - SKIP_BACK_SECONDS) : p.skip(-SKIP_BACK_SECONDS))} className={skipBtn}>
            <span className="relative inline-flex">
              <RotateCcw className={skipIcon} aria-hidden="true" />
              <span className={skipNum}>{SKIP_BACK_SECONDS}</span>
            </span>
          </button>
          <DemoDisabled when={noAudio} title={DEMO_AUDIO_TOOLTIP}>{playButton}</DemoDisabled>
          <button type="button" aria-label={`Forward ${SKIP_FORWARD_SECONDS} seconds`} disabled={!canSeek} onClick={() => (live ? seekLive(p.time + SKIP_FORWARD_SECONDS) : p.skip(SKIP_FORWARD_SECONDS))} className={skipBtn}>
            <span className="relative inline-flex">
              <RotateCw className={skipIcon} aria-hidden="true" />
              <span className={skipNum}>{SKIP_FORWARD_SECONDS}</span>
            </span>
          </button>
        </div>
        <div className="col-start-2 row-start-2 flex items-center justify-center gap-2 justify-self-center @min-[21rem]:contents">
          <button
            type="button"
            aria-label={p.muted ? 'Unmute' : 'Mute'}
            aria-pressed={p.muted}
            disabled={noAudio}
            onClick={p.toggleMute}
            className={`${ghostBtn} px-2 @min-[21rem]:col-start-1 @min-[21rem]:row-start-1 @min-[21rem]:justify-self-start`}
          >
            {p.muted ? (
              <VolumeX className="h-4 w-4 shrink-0" aria-hidden="true" />
            ) : (
              <Volume2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            )}
          </button>
          <button
            type="button"
            aria-label={`Playback speed ${formatRate(p.rate)}`}
            disabled={noAudio}
            onClick={p.cycleRate}
            className={`${ghostBtn} px-2 tabular-nums @min-[21rem]:col-start-3 @min-[21rem]:row-start-1 @min-[21rem]:justify-self-end`}
          >
            <Gauge className="h-4 w-4 shrink-0" aria-hidden="true" />
            {formatRate(p.rate)}
          </button>
        </div>
      </div>
      {progress.resumedAt > 0 && (
        <div data-testid="player-resumed" className="mt-2 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-center text-xs">
          <span className={progress.stale ? 'text-warning' : 'text-muted-foreground'}>
            {progress.stale
              ? `Resumed at ${formatTimestamp(progress.resumedAt)} from an earlier cut.`
              : `Resumed at ${formatTimestamp(progress.resumedAt)}.`}
          </span>
          <button
            type="button"
            onClick={() => {
              p.seek(0);
              progress.resetPosition();
            }}
            className={`${touchTarget} text-primary underline underline-offset-2 hover:text-primary/80 ${focusRing}`}
          >
            Start over
          </button>
        </div>
      )}
      {autoplayBlocked && <p role="status" className="mt-2 text-center text-sm text-muted-foreground">Stream is ready. Press play to start listening.</p>}
      {p.loading && !p.error && <p role="status" className="mt-2 text-center text-sm text-muted-foreground">Loading audio...</p>}
      {p.error && (
        <RetryNote
          message="Could not play this audio."
          label="Retry playback"
          onRetry={() => {
            if (live) {
              liveCtl.current.resetRetries?.();
              liveActiveRef.current = true;
            }
            p.retry();
          }}
        />
      )}
      {p.chaptersFailed && <RetryNote message="Could not load chapters." label="Retry chapters" onRetry={p.retryChapters} />}
    </div>
  );
}
