import { afterAll, afterEach, beforeEach, describe, it, expect } from 'vitest';
import { followerLabel, formatDurationHoursMinutes, keyLabel, formatPercent, formatElapsed, formatStageDetail, sentenceCase, cacheHit, formatTimestamp, formatDateShort, formatCost, formatDate, formatDateTime, formatDateTimeParts, formatDateTimeSeconds, formatTime } from './format';
import { setDisplayPrefs } from './displayPrefs';

// CI runs in UTC, where local and UTC fields agree. Pin a zone far from UTC for the whole file (before the
// fixtures below are built from local fields) so a helper that reads UTC fields instead of the browser's
// local ones fails here.
const ORIGINAL_ZONE = process.env.TZ;
process.env.TZ = 'Pacific/Kiritimati'; // UTC+14, no DST
afterAll(() => {
  if (ORIGINAL_ZONE === undefined) delete process.env.TZ; else process.env.TZ = ORIGINAL_ZONE;
});

describe('formatDurationHoursMinutes', () => {
  it.each([
    [0, ''],
    [undefined, ''],
    [59.4, '0m'],
    [60, '1m'],
    [3599, '59m'],
    [3600, '1h 0m'],
    [90061, '25h 1m'],
  ])('formats %s as %s', (seconds, expected) => {
    expect(formatDurationHoursMinutes(seconds)).toBe(expected);
  });

  it('formats null as empty string', () => {
    expect(formatDurationHoursMinutes(null as unknown as undefined)).toBe('');
  });
});

describe('keyLabel', () => {
  it('falls back for an empty label', () => {
    expect(keyLabel({ label: '' })).toBe('Unlabeled subscriber');
    expect(keyLabel({ label: 'Kitchen' })).toBe('Kitchen');
  });
});

describe('formatPercent', () => {
  it('treats values <= 1 as fractions', () => {
    expect(formatPercent(0.99)).toBe('99%');
    expect(formatPercent(0)).toBe('0%');
    expect(formatPercent(1)).toBe('100%');
  });
  it('accepts 0..100 values and rounds to an integer', () => {
    expect(formatPercent(99)).toBe('99%');
    expect(formatPercent(87.6)).toBe('88%');
  });
});

describe('formatElapsed', () => {
  it('formats seconds, minutes, and hours', () => {
    expect(formatElapsed(45)).toBe('45s');
    expect(formatElapsed(125)).toBe('2m 5s');
    expect(formatElapsed(3725)).toBe('1h 2m');
    expect(formatElapsed(7200)).toBe('2h');
    expect(formatElapsed(120)).toBe('2m');
  });
  it('rounds fractions and clamps bad input to 0s', () => {
    expect(formatElapsed(59.9)).toBe('1m');
    expect(formatElapsed(59.4)).toBe('59s');
    expect(formatElapsed(-3)).toBe('0s');
    expect(formatElapsed(NaN)).toBe('0s');
  });
});

describe('formatStageDetail', () => {
  it('formats seconds as minutes with one decimal', () => {
    expect(formatStageDetail({ processed: 894, total: 2706, unit: 'seconds' })).toBe('14.9 / 45.1 min');
  });
  it('formats chunks as counts', () => {
    expect(formatStageDetail({ processed: 3, total: 12, unit: 'chunks' })).toBe('3 / 12 chunks');
  });
  it('clamps processed to total and below zero', () => {
    expect(formatStageDetail({ processed: 3000, total: 2700, unit: 'seconds' })).toBe('45.0 / 45.0 min');
    expect(formatStageDetail({ processed: -5, total: 12, unit: 'chunks' })).toBe('0 / 12 chunks');
  });
  it('returns null when absent or total is not positive', () => {
    expect(formatStageDetail(undefined)).toBeNull();
    expect(formatStageDetail(null)).toBeNull();
    expect(formatStageDetail({ processed: 0, total: 0, unit: 'seconds' })).toBeNull();
  });
});

describe('sentenceCase', () => {
  it('upper-cases the first letter only', () => {
    expect(sentenceCase('queued (offline)')).toBe('Queued (offline)');
    expect(sentenceCase('')).toBe('');
  });
});

describe('cacheHit', () => {
  it('reports reads over input as a whole percent', () => {
    const hit = cacheHit(800, 100, 1000);
    expect(hit.text).toBe('80%');
    expect(hit.title).toMatch(/^800 read, 100 write of /);
  });
  it('caps the rate at 100% when reads exceed input', () => {
    expect(cacheHit(1500, 0, 1000).text).toBe('100%');
  });
  it('is blank without input or without cache traffic', () => {
    expect(cacheHit(10, 0, 0)).toEqual({ text: '' });
    expect(cacheHit(0, 0, 1000)).toEqual({ text: '' });
  });
});

describe('formatTimestamp', () => {
  it.each([
    [0, '0:00'],
    [5.9, '0:05'],
    [65, '1:05'],
    [3599, '59:59'],
    [3600, '1:00:00'],
    [3725, '1:02:05'],
    [-4, '0:00'],
    [NaN, '0:00'],
    [Infinity, '0:00'],
  ])('formats %s as %s', (s, expected) => {
    expect(formatTimestamp(s)).toBe(expected);
  });
});

describe('formatDateShort', () => {
  it('gives Mon/DD/YY and keeps the missing marker', () => {
    expect(formatDateShort('2026-11-14T15:30:00')).toBe('Nov/14/26');
    expect(formatDateShort('2026-09-05T15:30:00')).toBe('Sep/05/26');
    expect(formatDateShort(null)).toBe('-');
  });

  it('does not print NaN for an invalid date in any format', () => {
    for (const dateFormat of ['auto', 'mdy', 'iso'] as const) {
      setDisplayPrefs({ dateFormat });
      expect(formatDateShort('not a date')).toBe('-');
      expect(formatDate('not a date')).toBe('-');
    }
    setDisplayPrefs({ dateFormat: 'auto' });
  });
});

describe('formatCost', () => {
  it('keeps 4 decimals by default with no cap', () => {
    expect(formatCost(12.3456)).toBe('$12.3456');
    expect(formatCost(1234.5678)).toBe('$1234.5678');
  });

  it('compact drops to 2 decimals from $1 up and keeps 4 below', () => {
    expect(formatCost(12.3456, true)).toBe('$12.35');
    expect(formatCost(1234.5678, true)).toBe('$1234.57');
    expect(formatCost(0.9999, true)).toBe('$0.9999');
    expect(formatCost(0.99995, true)).toBe('$1.00');
    expect(formatCost(0.0004, true)).toBe('$0.0004');
  });
});

describe('date and time display preferences', () => {
  it('runs in the pinned zone', () => {
    expect(new Date('2026-12-07T12:00:00Z').getDate()).toBe(8);
  });

  it('formats in the browser zone, not UTC', () => {
    // 2026-12-07T12:00Z is already 02:00 on 8 December in Kiritimati.
    const instant = '2026-12-07T12:00:00Z';
    setDisplayPrefs({ dateFormat: 'iso', timeFormat: '24h' });
    expect(formatDate(instant)).toBe('2026-12-08');
    expect(formatDateShort(instant)).toBe('2026-12-08');
    expect(formatTime(instant)).toBe('02:00');
    expect(formatDateTime(instant)).toBe('2026-12-08 02:00');
    expect(formatDateTimeParts(instant, new Date('2026-12-20T00:00:00Z')).date).toBe('8 Dec');
    setDisplayPrefs({ dateFormat: 'mdy' });
    expect(formatDate(instant)).toBe('12/08/2026');
  });

  // Built from local fields so the expectations hold in any time zone.
  const iso = (y: number, m: number, d: number, h = 0, min = 0, s = 0) => new Date(y, m - 1, d, h, min, s).toISOString();
  const AFTERNOON = iso(2026, 12, 7, 15, 26, 5);
  const MORNING = iso(2026, 3, 4, 9, 5, 0);
  const NOW = new Date(2027, 5, 1); // a later year, so the year is shown

  afterEach(() => setDisplayPrefs({ dateFormat: 'auto', timeFormat: 'auto', weekStart: 'auto' }));

  describe('auto keeps the browser-locale output', () => {
    it('formatDate, formatDateTime, formatDateTimeParts', () => {
      const d = new Date(AFTERNOON);
      expect(formatDate(AFTERNOON)).toBe(d.toLocaleDateString());
      expect(formatDateTime(AFTERNOON)).toBe(d.toLocaleString([], {
        year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit',
      }));
      expect(formatDateTimeParts(AFTERNOON, NOW)).toEqual({
        date: d.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' }),
        time: d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }),
      });
      expect(formatDateTimeSeconds(AFTERNOON)).toBe(d.toLocaleString());
    });
    it('formatDateShort still prints Mon/DD/YY', () => {
      expect(formatDateShort(iso(2026, 11, 14))).toBe('Nov/14/26');
    });
  });

  describe.each([
    ['mdy', '12/07/2026', 'Dec 7, 2026', 'Dec 7', '11/14/26', '12/07/2026, '],
    ['dmy', '07/12/2026', '7 Dec 2026', '7 Dec', '14/11/26', '07/12/2026, '],
    ['iso', '2026-12-07', '7 Dec 2026', '7 Dec', '2026-11-14', '2026-12-07 '],
  ] as const)('%s', (format, numeric, withYear, withoutYear, short, dateTimePrefix) => {
    beforeEach(() => setDisplayPrefs({ dateFormat: format }));

    it('formatDate is numeric with two-digit day and month', () => {
      expect(formatDate(AFTERNOON)).toBe(numeric);
      expect(formatDate(iso(2026, 3, 4))).toBe(format === 'iso' ? '2026-03-04' : format === 'mdy' ? '03/04/2026' : '04/03/2026');
    });
    it('formatDateShort uses the numeric format', () => {
      expect(formatDateShort(iso(2026, 11, 14))).toBe(short);
    });
    it('formatDateTime joins the date and the time', () => {
      expect(formatDateTime(AFTERNOON)).toBe(`${dateTimePrefix}${formatTime(AFTERNOON)}`);
      expect(formatDateTimeSeconds(AFTERNOON)).toBe(`${dateTimePrefix}${formatTime(AFTERNOON, true)}`);
    });
    it('formatDateTimeParts spells the month in English and drops the current year', () => {
      expect(formatDateTimeParts(AFTERNOON, NOW).date).toBe(withYear);
      expect(formatDateTimeParts(AFTERNOON, new Date(2026, 11, 20)).date).toBe(withoutYear);
    });
  });

  it('missing values print a dash in every format', () => {
    setDisplayPrefs({ dateFormat: 'iso' });
    expect(formatDate(null)).toBe('-');
    expect(formatDateShort(null)).toBe('-');
    expect(formatDateTime(null)).toBe('-');
  });

  describe('time format', () => {
    it('12h shows an hour on a 12-hour clock with a meridiem', () => {
      setDisplayPrefs({ timeFormat: '12h' });
      expect(formatTime(AFTERNOON)).toMatch(/^3:26\sPM$/);
      expect(formatTime(MORNING)).toMatch(/^9:05\sAM$/);
      expect(formatTime(AFTERNOON, true)).toMatch(/^3:26:05\sPM$/);
      expect(formatDateTimeParts(AFTERNOON, NOW).time).toMatch(/^3:26\sPM$/);
    });
    it('24h shows a two-digit 24-hour clock', () => {
      setDisplayPrefs({ timeFormat: '24h' });
      expect(formatTime(AFTERNOON)).toBe('15:26');
      expect(formatTime(MORNING)).toBe('09:05');
      expect(formatTime(AFTERNOON, true)).toBe('15:26:05');
      expect(formatDateTimeParts(MORNING, NOW).time).toBe('09:05');
    });
    it('applies to formatDateTime with an automatic date', () => {
      setDisplayPrefs({ timeFormat: '24h' });
      expect(formatDateTime(AFTERNOON)).toContain('15:26');
      expect(formatDateTime(AFTERNOON)).not.toMatch(/PM/);
      expect(formatDateTimeSeconds(AFTERNOON)).toContain('15:26:05');
    });
  });
});

describe('followerLabel', () => {
  it('reads zero, one, and many', () => {
    expect(followerLabel(0)).toBe('No followers');
    expect(followerLabel(1)).toBe('1 follower');
    expect(followerLabel(3)).toBe('3 followers');
    expect(followerLabel(1200)).toBe('1,200 followers');
  });

  it('is empty when the backend sends no count', () => {
    expect(followerLabel(undefined)).toBeUndefined();
    expect(followerLabel(null)).toBeUndefined();
  });
});
