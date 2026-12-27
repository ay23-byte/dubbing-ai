/**
 * The health dashboard's judgement, tested without a browser (Phase 12).
 *
 * The point of these cases is the difference between "healthy" and "nothing has happened yet". A
 * dashboard that paints an empty deployment green is worse than no dashboard, because it is believed.
 */
import { describe, expect, it } from 'vitest';
import {
  ALERT_CATALOGUE,
  OPS_THRESHOLDS,
  formatBytes,
  formatSeconds,
  formatUsd,
  healthVerdict,
  type OpsHealth,
} from '../../src/lib/ops';

function payload(overrides: Partial<OpsHealth> = {}): OpsHealth {
  return {
    as_of: '2026-01-01T00:00:00.000Z',
    jobs: { queued: 0, running: 0, succeeded: 12, failed: 0, dead_letter: 0 },
    queue: { oldest_queued_seconds: 0, queued_stuck: 0, healthy: true },
    failures: { failed_last_24h: 0, dead_lettered: 0, dead_letters_open: 0 },
    throughput: { succeeded_last_24h: 12, mean_job_seconds: 90, worst_job_seconds: 310 },
    workers: { registered: 1, live: 1, stale: 0, by_pool: { cpu: 1 }, detail: [] },
    spend: { last_24h_usd: 0, total_usd: 0 },
    storage: { bytes: 1024, objects: 1, media_bytes: 1024, artefacts_bytes: 0 },
    providers: {},
    ...overrides,
  };
}

describe('health verdict', () => {
  it('is operational when a worker is live and nothing is waiting', () => {
    const result = healthVerdict(payload());
    expect(result.verdict).toBe('ok');
    expect(result.headline).toContain('1 worker live');
    expect(result.reasons).toEqual([]);
  });

  it('is critical when work is waiting with no live worker', () => {
    const result = healthVerdict(
      payload({ jobs: { queued: 4, running: 0 }, workers: { registered: 1, live: 0, stale: 1, by_pool: { cpu: 1 }, detail: [] } }),
    );
    expect(result.verdict).toBe('critical');
    expect(result.reasons.join(' ')).toMatch(/4 job\(s\) waiting with no live worker/);
  });

  it('is critical when a dead letter awaits a redrive', () => {
    const result = healthVerdict(payload({ failures: { failed_last_24h: 1, dead_lettered: 1, dead_letters_open: 1 } }));
    expect(result.verdict).toBe('critical');
  });

  it('is degraded, not critical, when the queue is slow but workers are alive', () => {
    const result = healthVerdict(
      payload({ jobs: { queued: 7, running: 1 }, queue: { oldest_queued_seconds: OPS_THRESHOLDS.queuedSeconds + 60, queued_stuck: 2, healthy: false } }),
    );
    expect(result.verdict).toBe('degraded');
    expect(result.headline).toBe('Needs attention');
    expect(result.reasons.some((reason) => reason.includes('oldest queued job'))).toBe(true);
  });

  it('is degraded when failures cross the daily threshold', () => {
    const result = healthVerdict(payload({ failures: { failed_last_24h: OPS_THRESHOLDS.failedLast24h, dead_lettered: 0, dead_letters_open: 0 } }));
    expect(result.verdict).toBe('degraded');
  });

  it('is unknown — never ok — when nothing has ever run', () => {
    const result = healthVerdict(
      payload({
        jobs: {},
        throughput: { succeeded_last_24h: 0, mean_job_seconds: 0, worst_job_seconds: 0 },
        workers: { registered: 0, live: 0, stale: 0, by_pool: {}, detail: [] },
      }),
    );
    expect(result.verdict).toBe('unknown');
    expect(result.reasons.join(' ')).toMatch(/Nothing has run yet/);
  });

  it('is unknown when the payload is missing', () => {
    expect(healthVerdict(null).verdict).toBe('unknown');
    // A malformed payload is a bug, not a healthy platform.
    expect(healthVerdict({ as_of: 'x' } as unknown as OpsHealth).verdict).toBe('unknown');
  });
});

describe('formatting', () => {
  it('formats bytes with binary units and no false precision', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(999)).toBe('999 B');
    expect(formatBytes(1536)).toBe('1.5 KiB');
    expect(formatBytes(5 * 1024 ** 3)).toBe('5.0 GiB');
    expect(formatBytes(Number.NaN)).toBe('0 B');
  });

  it('formats durations the way an operator reads them', () => {
    expect(formatSeconds(0)).toBe('0 s');
    expect(formatSeconds(42)).toBe('42 s');
    expect(formatSeconds(600)).toBe('10.0 min');
    expect(formatSeconds(7200)).toBe('2.0 h');
  });

  it('keeps cents visible for small amounts', () => {
    expect(formatUsd(0)).toBe('$0.0000');
    expect(formatUsd(0.0123)).toBe('$0.0123');
    expect(formatUsd(12.5)).toBe('$12.50');
  });
});

describe('alert catalogue', () => {
  it('names every condition the dashboard judges, so the two cannot drift silently', () => {
    const names = ALERT_CATALOGUE.map((alert) => alert.name);
    expect(names).toEqual(
      expect.arrayContaining(['QueueStalled', 'NoLiveWorkers', 'JobFailureRate', 'DeadLettersOpen', 'ProviderUnavailable']),
    );
    expect(ALERT_CATALOGUE.filter((alert) => alert.severity === 'critical').map((alert) => alert.name)).toEqual(
      expect.arrayContaining(['NoLiveWorkers', 'DeadLettersOpen', 'ProviderUnavailable']),
    );
  });
});
