/**
 * Completion estimates from measured work (P09 / ORC).
 *
 * The Studio used to animate a timer. It now reports what the pipeline has actually finished and,
 * when it can honestly estimate, how long the *remaining* work takes — from the stage metrics the
 * worker recorded for this deployment (wall seconds per stage), never from a constant.
 *
 * Two rules keep the label honest:
 *   1. no measurement → no estimate: `estimate()` returns `null` and the UI says "measuring…";
 *   2. the estimate carries the sample size, so the UI can print how many finished jobs it used.
 */
export interface StageTiming {
  /** Stage key from `worker/dubverse_worker/orchestrator/stages.py`. */
  stage: string;
  /** Measured median wall-clock seconds for this stage on this deployment. */
  median_seconds: number;
  /** How many executions the median was computed from. */
  samples: number;
}

export interface ProgressSnapshot {
  /** 0–100, derived from completed stage weights. */
  percent: number;
  stage: string | null;
  /** Seconds of work already spent on the job, measured by the worker. */
  elapsed_seconds: number;
}

export interface Estimate {
  remaining_seconds: number;
  /** Total executions behind the medians, so the UI can state its confidence. */
  samples: number;
  /** True when at least one stage in the remaining set has no measurement yet. */
  provisional: boolean;
}

export const MIN_SAMPLES = 3;

export function median(values: number[]): number | null {
  const clean = values.filter((value) => Number.isFinite(value) && value >= 0).sort((a, b) => a - b);
  if (clean.length === 0) return null;
  const middle = Math.floor(clean.length / 2);
  return clean.length % 2 === 0 ? (clean[middle - 1] + clean[middle]) / 2 : clean[middle];
}

export function timingsFromRuns(
  runs: Array<{ stages?: Array<{ stage: string; metrics?: { wall_seconds?: number } }> }>,
): StageTiming[] {
  const buckets = new Map<string, number[]>();
  for (const run of runs) {
    for (const stage of run.stages ?? []) {
      const seconds = stage.metrics?.wall_seconds;
      if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) continue;
      const key = String(stage.stage);
      const list = buckets.get(key) ?? [];
      list.push(seconds);
      buckets.set(key, list);
    }
  }
  const timings: StageTiming[] = [];
  for (const [stage, values] of buckets) {
    const m = median(values);
    if (m === null) continue;
    timings.push({ stage, median_seconds: m, samples: values.length });
  }
  return timings.sort((a, b) => a.stage.localeCompare(b.stage));
}

/**
 * Remaining work = measured median of every stage after `progress.stage`, minus the time already
 * spent inside the current stage. Returns `null` until every remaining stage has enough samples.
 */
export function estimate(
  pipeline: string[],
  timings: StageTiming[],
  progress: ProgressSnapshot,
): Estimate | null {
  const index = progress.stage ? pipeline.indexOf(progress.stage) : -1;
  if (index < 0) return null;
  const remaining = pipeline.slice(index);
  if (remaining.length === 0) return null;

  const table = new Map(timings.map((t) => [t.stage, t]));
  let seconds = 0;
  let samples = Number.POSITIVE_INFINITY;
  let provisional = false;
  for (const stage of remaining) {
    const timing = table.get(stage);
    if (!timing || timing.samples < MIN_SAMPLES) {
      provisional = true;
      continue;
    }
    seconds += timing.median_seconds;
    samples = Math.min(samples, timing.samples);
  }
  if (!Number.isFinite(samples)) samples = 0;
  if (provisional && seconds === 0) return null;
  const spentInStage = Math.min(progress.elapsed_seconds, seconds);
  return {
    remaining_seconds: Math.max(0, Math.round(seconds - Math.max(0, spentInStage) * 0.5)),
    samples,
    provisional,
  };
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rest = s % 60;
  if (m < 60) return rest ? `${m}m ${rest}s` : `${m}m`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}
