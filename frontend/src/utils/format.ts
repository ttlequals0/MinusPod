// Shared, output-stable formatting helpers. Each function here had multiple
// byte-identical copies inlined across pages/components before consolidation.

import type { StageDetail } from '../api/status';
import { getDisplayPrefs } from './displayPrefs';

// Clock-style timestamp: `H:MM:SS` from one hour up, else `M:SS`; integer seconds (each field floored). Used
// for audio positions and, via settingsUtils.formatDuration, episode lengths. NaN, Infinity and negatives read 0:00.
export function formatTimestamp(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) seconds = 0;
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0) return `${h}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
  return `${m}:${s.toString().padStart(2, '0')}`;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const two = (n: number) => String(n).padStart(2, '0');

// Numeric date in the chosen format (local time); yearDigits 2 prints a two-digit year. 'auto' is not handled here.
function numericDate(d: Date, format: 'mdy' | 'dmy' | 'iso', yearDigits: 2 | 4 = 4): string {
  const day = two(d.getDate());
  const month = two(d.getMonth() + 1);
  const year = yearDigits === 4 ? String(d.getFullYear()).padStart(4, '0') : two(d.getFullYear() % 100);
  if (format === 'iso') return `${year}-${month}-${day}`;
  return format === 'mdy' ? `${month}/${day}/${year}` : `${day}/${month}/${year}`;
}

// Time-of-day Intl options for the chosen time format; 'auto' leaves the choice to the browser locale.
function timeOptions(seconds: boolean): Intl.DateTimeFormatOptions {
  const tf = getDisplayPrefs().timeFormat;
  const base: Intl.DateTimeFormatOptions = {
    hour: tf === '24h' ? '2-digit' : 'numeric',
    minute: '2-digit',
    ...(seconds ? { second: '2-digit' as const } : {}),
  };
  if (tf === '12h') return { ...base, hour12: true };
  if (tf === '24h') return { ...base, hourCycle: 'h23' };
  return base;
}

// Time of day, e.g. "3:26 PM" or "15:26" ("3:26:05 PM" with seconds), honouring the time format.
export function formatTime(dateStr: string | Date, seconds = false): string {
  const d = typeof dateStr === 'string' ? new Date(dateStr) : dateStr;
  return d.toLocaleTimeString([], timeOptions(seconds));
}

// Locale date (no time), `-` for a missing value.
export function formatDate(dateStr: string | null): string {
  if (!dateStr) return '-';
  const d = new Date(dateStr);
  const { dateFormat } = getDisplayPrefs();
  if (Number.isNaN(d.getTime())) return '-';
  if (dateFormat === 'auto') return d.toLocaleDateString();
  return numericDate(d, dateFormat);
}

// Mon/DD/YY (e.g. Nov/14/26) for the automatic format, numeric with a two-digit year otherwise
// (11/14/26, 14/11/26, 2026-11-14); local time; `-` for a missing value.
export function formatDateShort(dateStr: string | null): string {
  if (!dateStr) return '-';
  const d = new Date(dateStr);
  if (Number.isNaN(d.getTime())) return '-';
  const { dateFormat } = getDisplayPrefs();
  if (dateFormat === 'iso') return numericDate(d, 'iso');
  if (dateFormat !== 'auto') return numericDate(d, dateFormat, 2);
  return `${MONTHS[d.getMonth()]}/${two(d.getDate())}/${two(d.getFullYear() % 100)}`;
}

// Display name for a subscriber key, which may have no label.
export function keyLabel(key: { label: string }): string {
  return key.label || 'Unlabeled subscriber';
}

// Locale date plus short time (e.g. "7/12/2026, 3:26 PM"), `-` for a
// missing value. Used where the freshness of a timestamp matters (feed
// refresh times).
export function formatDateTime(dateStr: string | null): string {
  return dateTimeString(dateStr, false);
}

// Same as formatDateTime with seconds, for detail views where the exact moment matters.
export function formatDateTimeSeconds(dateStr: string | null): string {
  return dateTimeString(dateStr, true);
}

function dateTimeString(dateStr: string | null, seconds: boolean): string {
  if (!dateStr) return '-';
  const d = new Date(dateStr);
  const { dateFormat, timeFormat } = getDisplayPrefs();
  if (dateFormat === 'auto' && timeFormat === 'auto' && seconds) return d.toLocaleString();
  if (dateFormat === 'auto' || Number.isNaN(d.getTime())) {
    return d.toLocaleString([], {
      year: 'numeric', month: 'numeric', day: 'numeric', ...timeOptions(seconds),
    });
  }
  return `${numericDate(d, dateFormat)}${dateFormat === 'iso' ? ' ' : ', '}${formatTime(d, seconds)}`;
}

// Short date and time as separate parts so a narrow tile can break between them; the date
// drops the year within the current year ("Mar 4," and "3:26 PM"; "4 Mar" for day-first formats).
export function formatDateTimeParts(dateStr: string, now = new Date()): { date: string; time: string } {
  const date = new Date(dateStr);
  const { dateFormat } = getDisplayPrefs();
  const withYear = date.getFullYear() !== now.getFullYear();
  let dateText: string;
  if (dateFormat === 'auto') {
    dateText = date.toLocaleDateString([], {
      month: 'short', day: 'numeric', ...(withYear ? { year: 'numeric' } : {}),
    });
  } else if (dateFormat === 'mdy') {
    dateText = `${MONTHS[date.getMonth()]} ${date.getDate()}${withYear ? `, ${date.getFullYear()}` : ''}`;
  } else {
    dateText = `${date.getDate()} ${MONTHS[date.getMonth()]}${withYear ? ` ${date.getFullYear()}` : ''}`;
  }
  return { date: dateText, time: formatTime(date) };
}

// Past time relative to now ("just now", "5m ago", "3h ago", "2d ago").
export function formatTimeAgo(dateStr: string, now = Date.now()): string {
  const minutes = Math.floor((now - new Date(dateStr).getTime()) / 60000);
  if (!Number.isFinite(minutes) || minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

// Compact stats duration: `Ns` under a minute, `N.Nm` under an hour, else
// `N.Nh`. Distinct from formatTimestamp (clock-style) and
// settingsUtils.formatDuration (episode lengths).
export function formatStatsDuration(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

// Episode-list duration: `Xh Ym` at or above one hour, else `Xm`. '' for a
// falsy value (0, null, undefined).
export function formatDurationHoursMinutes(seconds?: number): string {
  if (!seconds) return '';
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m`;
}

// First letter upper-cased.
export function sentenceCase(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// LLM cost with sub-cent precision; compact keeps 2 decimals from $1 up for table cells.
export function formatCost(cost: number, compact = false): string {
  const full = cost.toFixed(4);
  return `$${compact && Math.abs(Number(full)) >= 1 ? cost.toFixed(2) : full}`;
}

// ISO datetime -> the value a <input type="datetime-local"> expects
// (local time, 'YYYY-MM-DDTHH:mm'). '' for a missing/unparseable value.
export function toDatetimeLocalInput(dateStr?: string | null): string {
  if (!dateStr) return '';
  const d = new Date(dateStr);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// Reverse of toDatetimeLocalInput: a datetime-local input value (read by the
// Date constructor in the browser's local timezone) to the ISO 8601 UTC
// string the backend accepts. '' -> undefined (field left blank).
export function fromDatetimeLocalInput(value: string): string | undefined {
  if (!value) return undefined;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? undefined : d.toISOString();
}

// Whole-number percent. Values <= 1 are fractions (0.99 -> '99%'); larger values are already percent.
export function formatPercent(value: number): string {
  const pct = value <= 1 ? value * 100 : value;
  return `${Math.round(pct)}%`;
}

export function formatTokenCount(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(1)}M`;
  if (tokens >= 1_000) return `${(tokens / 1_000).toFixed(1)}K`;
  return String(tokens);
}

// Reads over input; null when there is nothing to show (no input, or no cache traffic).
function cacheHitRate(read: number, write: number, input: number): number | null {
  if (!input || (!read && !write)) return null;
  return Math.min(read / input, 1);
}

// text is '' when there is no rate to show.
export function cacheHit(read: number, write: number, input: number): { text: string; title?: string } {
  const rate = cacheHitRate(read, write, input);
  if (rate == null) return { text: '' };
  return {
    text: formatPercent(rate),
    title: `${formatTokenCount(read)} read, ${formatTokenCount(write)} write of ${formatTokenCount(input)} input`,
  };
}

// Stage sub-progress for the job meta line: '14.9 / 45.1 min' or '3 / 12 chunks'; null when absent or total is 0.
export function formatStageDetail(detail: StageDetail | null | undefined): string | null {
  if (!detail || !Number.isFinite(detail.total) || detail.total <= 0) return null;
  const processed = Math.max(0, Math.min(detail.total, Number.isFinite(detail.processed) ? detail.processed : 0));
  if (detail.unit === 'chunks') return `${Math.floor(processed)} / ${Math.floor(detail.total)} chunks`;
  return `${(processed / 60).toFixed(1)} / ${(detail.total / 60).toFixed(1)} min`;
}

// Elapsed or summed duration, rounded to whole seconds; zero trailing units are dropped: '45s', '2m 5s', '1h 2m'.
export function formatElapsed(seconds: number): string {
  const total = Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds) : 0;
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return m > 0 ? `${h}h ${m}m` : `${h}h`;
  if (m > 0) return s > 0 ? `${m}m ${s}s` : `${m}m`;
  return `${s}s`;
}

// Follower count line; undefined when the backend does not report one.
export function followerLabel(count?: number | null): string | undefined {
  if (count === undefined || count === null) return undefined;
  return count === 0 ? 'No followers' : plural(count, 'follower', true);
}

export function plural(n: number, word: string, pluralOrGrouped?: string | boolean, grouped = false): string {
  const useGrouped = typeof pluralOrGrouped === 'boolean' ? pluralOrGrouped : grouped;
  const pluralWord = typeof pluralOrGrouped === 'string' ? pluralOrGrouped : `${word}s`;
  return `${useGrouped ? n.toLocaleString() : n} ${n === 1 ? word : pluralWord}`;
}
