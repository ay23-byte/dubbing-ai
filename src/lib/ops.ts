/**
 * Presentation logic for the administrative health dashboard (Phase 12).
 *
 * Kept out of the component so it can be tested without a browser, and so the thresholds live in one
 * place. The verdict is deliberately blunt: it says *why* the platform is degraded, and it refuses to
 * call an empty payload healthy. "No jobs have ever run" and "every job is fine" are different states,
 * and an operator who is paged at 3am needs to see which one they are in.
 */

export interface OpsHealth {
  as_of: string;
  jobs: Record<string, number>;
  queue: { oldest_queued_seconds: number; queued_stuck: number; healthy: boolean };
  failures: { failed_last_24h: number; dead_lettered: number; dead_letters_open: number };
  throughput: { succeeded_last_24h: number; mean_job_seconds: number; worst_job_seconds: number };
  workers: {
    registered: number;
    live: number;
    stale: number;
    by_pool: Record<string, number>;
    detail: Array<Record<string, unknown>>;
  };
  spend: { last_24h_usd: number; total_usd: number };
  storage: { bytes: number; objects: number; media_bytes: number; artefacts_bytes: number };
  providers: Record<string, unknown>;
  /** Commercial readiness: absent when the catalogue could not be read. */
  billing?: {
    mode: string;
    live_ready: boolean;
    placeholders: Array<{ kind: string; code: string; price_id: string; env: string }>;
    required_variables: string[];
  };
}

export type Verdict = 'ok' | 'degraded' | 'critical' | 'unknown';

export interface VerdictResult {
  verdict: Verdict;
  headline: string;
  reasons: string[];
}

/** Thresholds agreed in `docs/OPERATIONS.md`; a change here should change the alert rules too. */
export const OPS_THRESHOLDS = {
  /** Waiting longer than this means the queue is not draining (alert: `QueueStalled`). */
  queuedSeconds: 600,
  /** A day with more failures than this is not normal churn (alert: `JobFailureRate`). */
  failedLast24h: 5,
  /** Un-redriven dead letters are work a customer is waiting for. */
  deadLettersOpen: 1,
} as const;

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  const exponent = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** exponent;
  return `${value >= 100 || exponent === 0 ? Math.round(value) : value.toFixed(1)} ${units[exponent]}`;
}

export function formatSeconds(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '0 s';
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 5400) return `${(seconds / 60).toFixed(1)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

export function formatUsd(amount: number): string {
  const value = Number.isFinite(amount) ? amount : 0;
  return `$${value.toFixed(value < 1 ? 4 : 2)}`;
}

/**
 * Judge a payload.
 *
 * `critical` — nothing can make progress: no live worker while work is waiting, or dead letters piling
 * up; `degraded` — work is flowing but something needs a human; `ok` — every threshold is met and there
 * is evidence the platform is actually doing something (a live worker, or a completed job); `unknown` —
 * the payload is empty or malformed, which is a payload bug, not a healthy platform.
 */
export function healthVerdict(payload: OpsHealth | null | undefined): VerdictResult {
  if (!payload || !payload.jobs || !payload.workers) {
    return { verdict: 'unknown', headline: 'No health payload', reasons: ['The endpoint returned no data.'] };
  }

  const reasons: string[] = [];
  const waiting = (payload.jobs.queued ?? 0) + (payload.jobs.running ?? 0);
  const deadLetters = payload.failures?.dead_letters_open ?? 0;
  const stale = payload.workers.stale ?? 0;
  const live = payload.workers.live ?? 0;
  const oldest = payload.queue?.oldest_queued_seconds ?? 0;
  const failed = payload.failures?.failed_last_24h ?? 0;

  let verdict: Verdict = 'ok';

  const escalate = (next: Verdict) => {
    const rank: Record<Verdict, number> = { unknown: 0, ok: 1, degraded: 2, critical: 3 };
    if (rank[next] > rank[verdict]) verdict = next;
  };

  if (waiting > 0 && live === 0) {
    reasons.push(`${waiting} job(s) waiting with no live worker to run them.`);
    escalate('critical');
  }
  if (deadLetters >= OPS_THRESHOLDS.deadLettersOpen) {
    reasons.push(`${deadLetters} dead letter(s) await a redrive.`);
    escalate('critical');
  }
  if (oldest > OPS_THRESHOLDS.queuedSeconds) {
    reasons.push(`The oldest queued job has waited ${formatSeconds(oldest)}.`);
    escalate('degraded');
  }
  if (failed >= OPS_THRESHOLDS.failedLast24h) {
    reasons.push(`${failed} jobs failed in the last 24 hours.`);
    escalate('degraded');
  }
  if (stale > 0) {
    reasons.push(`${stale} worker(s) have a stale heartbeat.`);
    escalate('degraded');
  }
  if (payload.failures?.dead_lettered) {
    reasons.push(`${payload.failures.dead_lettered} job(s) are in the dead-letter state.`);
    escalate('degraded');
  }

  if (verdict === 'ok' && live === 0 && (payload.throughput?.succeeded_last_24h ?? 0) === 0) {
    // No worker and no completed work is not "healthy": it is a deployment that has not started yet.
    return {
      verdict: 'unknown',
      headline: 'No worker and no completed jobs',
      reasons: ['Nothing has run yet. Check that a worker is deployed and can reach the queue.'],
    };
  }

  const headline =
    verdict === 'ok'
      ? `${live} worker${live === 1 ? '' : 's'} live, ${payload.jobs.queued ?? 0} queued`
      : verdict === 'degraded'
        ? 'Needs attention'
        : 'Not processing work';

  return { verdict, headline, reasons };
}

/** The alert names an operator should expect to fire, mapped to the condition that fires them. */
export const ALERT_CATALOGUE = [
  { name: 'QueueStalled', condition: `oldest queued job > ${OPS_THRESHOLDS.queuedSeconds}s`, severity: 'warning' },
  { name: 'NoLiveWorkers', condition: 'queued jobs > 0 and live workers = 0', severity: 'critical' },
  { name: 'JobFailureRate', condition: `failed jobs (24h) >= ${OPS_THRESHOLDS.failedLast24h}`, severity: 'warning' },
  { name: 'DeadLettersOpen', condition: `dead letters open >= ${OPS_THRESHOLDS.deadLettersOpen}`, severity: 'critical' },
  { name: 'ProviderUnavailable', condition: 'dubverse_readiness{required="true"} = 0 for 10m', severity: 'critical' },
  { name: 'SpendCapApproaching', condition: 'spend (24h) > 80% of MONTHLY_SPEND_CAP_USD', severity: 'warning' },
  { name: 'StorageGrowing', condition: 'storage bytes rising > 10 GiB/day', severity: 'info' },
] as const;
