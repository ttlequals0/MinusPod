import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { useRef } from 'react';
import { ApiError } from '../api/client';
import type { ListeningProgress } from '../api/types';
import { DEVICE_ID_KEY, getDeviceId, resumePosition, SAVE_INTERVAL_MS, useListeningProgress } from './useListeningProgress';

const { mockGet, mockSync, demo } = vi.hoisted(() => ({ mockGet: vi.fn(), mockSync: vi.fn(), demo: { on: false } }));
vi.mock('../api/listening', () => ({
  getEpisodeListening: (...a: unknown[]) => mockGet(...a),
  syncListening: (...a: unknown[]) => mockSync(...a),
}));
vi.mock('../demo/flag', () => ({ get IS_DEMO() { return demo.on; } }));

const entry = (over: Partial<ListeningProgress> = {}): ListeningProgress => ({
  slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', positionSeconds: 120, durationSeconds: 600, played: false,
  processedVersion: 1, currentProcessedVersion: 1, stale: false, changedAt: 1, deviceId: 'other', deleted: false, ...over,
});

describe('resumePosition', () => {
  it('resumes at the stored position', () => expect(resumePosition(entry(), 600)).toBe(120));
  it('starts at 0 with nothing stored', () => expect(resumePosition(null, 600)).toBe(0));
  it('starts at 0 for a played episode', () => expect(resumePosition(entry({ played: true }), 600)).toBe(0));
  it('starts at 0 within 30 seconds of the end', () => {
    expect(resumePosition(entry({ positionSeconds: 570 }), 600)).toBe(0);
    expect(resumePosition(entry({ positionSeconds: 569 }), 600)).toBe(569);
  });
  it('falls back to the stored duration when the audio has none yet', () => {
    expect(resumePosition(entry({ positionSeconds: 590 }), 0)).toBe(0);
  });
  it('still resumes a stale entry', () => expect(resumePosition(entry({ stale: true }), 600)).toBe(120));
});

describe('getDeviceId', () => {
  beforeEach(() => localStorage.clear());
  it('creates an id once and keeps it', () => {
    const first = getDeviceId();
    expect(first.length).toBeGreaterThan(0);
    expect(first.length).toBeLessThanOrEqual(64);
    expect(localStorage.getItem(DEVICE_ID_KEY)).toBe(first);
    expect(getDeviceId()).toBe(first);
  });
});

let time = 0;
let paused = true;
let ended = false;

function makeAudio() {
  const audio = document.createElement('audio');
  Object.defineProperty(audio, 'currentTime', { configurable: true, get: () => time, set: (v: number) => { time = v; } });
  Object.defineProperty(audio, 'duration', { configurable: true, get: () => 600 });
  Object.defineProperty(audio, 'readyState', { configurable: true, get: () => 1 });
  Object.defineProperty(audio, 'ended', { configurable: true, get: () => ended });
  Object.defineProperty(audio, 'paused', { configurable: true, get: () => paused });
  return audio;
}

function Harness({ audio }: { audio: HTMLAudioElement }) {
  const ref = useRef<HTMLAudioElement | null>(audio);
  useListeningProgress(ref, { slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6' });
  return null;
}

const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });
const play = (audio: HTMLAudioElement) => act(() => { paused = false; audio.dispatchEvent(new Event('play')); });
const pause = (audio: HTMLAudioElement) => act(() => { paused = true; audio.dispatchEvent(new Event('pause')); });

beforeEach(() => {
  time = 0; paused = true; ended = false; demo.on = false;
  localStorage.clear();
  mockGet.mockReset();
  mockSync.mockReset();
  mockSync.mockResolvedValue({ cursor: 3, serverTime: 1, hasMore: false, progress: [] });
});
afterEach(() => vi.useRealTimers());

describe('useListeningProgress', () => {
  it('resumes at the stored position', async () => {
    mockGet.mockResolvedValue(entry());
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(120);
  });

  it('starts at 0 when nothing is stored (404)', async () => {
    mockGet.mockRejectedValue(new ApiError('none', 404));
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(0);
    expect(mockSync).not.toHaveBeenCalled();
  });

  it.each([[{ played: true }], [{ positionSeconds: 580 }]])('does not resume %j', async (over) => {
    mockGet.mockResolvedValue(entry(over));
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(0);
  });

  it('does not move playback the user already moved', async () => {
    mockGet.mockResolvedValue(entry());
    time = 45;
    render(<Harness audio={makeAudio()} />);
    await flush();
    expect(time).toBe(45);
  });

  it('saves on pause with the device id and corrected-clock inputs', async () => {
    mockGet.mockResolvedValue(null);
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 61;
    pause(audio);
    expect(mockSync).toHaveBeenCalledTimes(1);
    const [body, keepalive] = mockSync.mock.calls[0];
    expect(keepalive).toBe(false);
    expect(body).toMatchObject({ deviceId: getDeviceId(), since: 0 });
    expect(body.progress[0]).toMatchObject({
      slug: 'example-podcast', episodeId: 'a1b2c3d4e5f6', positionSeconds: 61, played: false, durationSeconds: 600,
    });
  });

  it('saves every 30 seconds while playing', async () => {
    vi.useFakeTimers();
    mockGet.mockResolvedValue(null);
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 10;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS); });
    time = 40;
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS); });
    expect(mockSync).toHaveBeenCalledTimes(2);
    expect(mockSync.mock.calls[1][0].since).toBe(3);
    time = 41;
    pause(audio);
    act(() => { vi.advanceTimersByTime(SAVE_INTERVAL_MS * 3); });
    expect(mockSync).toHaveBeenCalledTimes(3);
  });

  it('marks played at the end, once', async () => {
    mockGet.mockResolvedValue(null);
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 600;
    ended = true;
    pause(audio);
    act(() => { audio.dispatchEvent(new Event('ended')); });
    expect(mockSync).toHaveBeenCalledTimes(1);
    expect(mockSync.mock.calls[0][0].progress[0]).toMatchObject({ played: true, positionSeconds: 600 });
  });

  it('saves with keepalive when the page is hidden or unloads', async () => {
    mockGet.mockResolvedValue(null);
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    time = 30;
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    expect(mockSync.mock.calls[0][1]).toBe(true);
  });

  it('saves nothing before playback starts, so a visit cannot overwrite the stored position', async () => {
    mockGet.mockResolvedValue(entry());
    const { unmount } = render(<Harness audio={makeAudio()} />);
    await flush();
    act(() => { window.dispatchEvent(new Event('pagehide')); });
    unmount();
    expect(mockSync).not.toHaveBeenCalled();
  });

  it('makes no request in the demo build', async () => {
    demo.on = true;
    const audio = makeAudio();
    render(<Harness audio={audio} />);
    await flush();
    play(audio);
    pause(audio);
    expect(mockGet).not.toHaveBeenCalled();
    expect(mockSync).not.toHaveBeenCalled();
  });
});
