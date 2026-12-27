/**
 * Operational health reads for the administrative dashboard (Phase 12).
 *
 * This is the API-side twin of `worker/dubverse_worker/observability.py`: the worker exposes the same
 * facts as Prometheus text for scrapers, and this module exposes them as JSON for the console that an
 * operator opens when an alert fires. Both read from the same tables, so the dashboard and the alert
 * cannot disagree about how many jobs are queued.
 *
 * Three decisions worth keeping:
 *
 *   1. **The queries are read-only.** Nothing here claims, retries, redrives or deletes. An operator's
 *      dashboard must not change the state it is describing; redrive is an explicit POST elsewhere.
 *   2. **Every window is server-side.** "Last 24 hours" is `now() - interval '24 hours'` in SQL, not a
 *      timestamp computed in the browser, so two operators in different time zones see the same number.
 *   3. **Provider availability is configuration, not a probe.** The API cannot reach into a worker's
 *      model files; it reports what this deployment is configured to use and lets the worker's own
 *      `/ready` be the authority on whether it can run.
 */

/** A heartbeat older than this is stale; the reaper uses the same definition (migration 0012). */
export const STALE_HEARTBEAT_SECONDS = 120;

const SUMMARY = `
  select
      (select coalesce(json_object_agg(status, count), '{}'::json) from (
          select status, count(*)::int as count from dubbing_jobs group by status
      ) s)                                                                    as jobs_by_status,
      (select coalesce(extract(epoch from now() - min(coalesce(next_attempt_at, created_at))), 0)
         from dubbing_jobs where status = 'queued')                           as oldest_queued_seconds,
      (select coalesce(count(*), 0)::int from dubbing_jobs
        where status = 'dead_letter')                                         as dead_lettered,
      (select coalesce(count(*), 0)::int from dead_letters
        where redriven_at is null)                                            as dead_letters_open,
      (select coalesce(count(*), 0)::int from dubbing_jobs
        where status = 'failed' and updated_at > now() - interval '24 hours') as failed_last_24h,
      (select coalesce(count(*), 0)::int from dubbing_jobs
        where status = 'succeeded' and updated_at > now() - interval '24 hours') as succeeded_last_24h,
      (select coalesce(avg(extract(epoch from (updated_at - created_at))), 0)
         from dubbing_jobs
        where status = 'succeeded' and updated_at > now() - interval '24 hours') as mean_job_seconds,
      (select coalesce(max(extract(epoch from (updated_at - created_at))), 0)
         from dubbing_jobs
        where status = 'succeeded' and updated_at > now() - interval '24 hours') as worst_job_seconds,
      (select coalesce(sum(cost_usd), 0) from usage_events
        where created_at > now() - interval '24 hours')                       as spend_last_24h_usd,
      (select coalesce(sum(cost_usd), 0) from usage_events)                   as spend_total_usd,
      (select coalesce(sum(bytes), 0) from media_assets where deleted_at is null) as storage_bytes,
      (select coalesce(count(*), 0)::int from media_assets where deleted_at is null) as storage_objects,
      (select coalesce(sum(bytes), 0) from media_assets
        where deleted_at is null and bucket = 'media')                        as storage_media_bytes,
      (select coalesce(sum(bytes), 0) from media_assets
        where deleted_at is null and bucket = 'artefacts')                    as storage_artefacts_bytes,
      (select coalesce(count(*), 0)::int from dubbing_jobs
        where status = 'queued' and coalesce(next_attempt_at, created_at) < now() - interval '10 minutes')
                                                                              as queued_stuck
`;

const WORKERS = `
  select worker_id, pool, status, concurrency,
         extract(epoch from (now() - heartbeat_at)) as heartbeat_age_seconds,
         jobs_completed, jobs_failed, round(cpu_seconds::numeric, 3) as cpu_seconds,
         last_error
    from worker_registry
   order by heartbeat_at desc
   limit 50
`;

const PROVIDER_EVENTS = `
  select kind, provider, count(*)::int as events, coalesce(sum(cost_usd), 0) as cost_usd
    from usage_events
   where created_at > now() - interval '24 hours'
   group by kind, provider
   order by kind, provider
`;

const number = (value) => (value === null || value === undefined ? 0 : Number(value));
const tally = (byStatus, status) => Number(byStatus?.[status] ?? 0);

/**
 * @param {(sql: string, params?: unknown[]) => Promise<any[]>} run
 */
export function createOpsStore(run) {
  return {
    /**
     * The dashboard payload: counts, latency, failures, spend, storage and worker liveness.
     *
     * @param {{ providerStatus?: () => Promise<Record<string, any>> }} options
     */
    async health({ providerStatus } = {}) {
      const summary = (await run(SUMMARY))[0] ?? {};
      const workers = await run(WORKERS);
      const byStatus = summary.jobs_by_status ?? {};

      const live = workers.filter(
        (worker) => worker.status !== 'dead' && number(worker.heartbeat_age_seconds) <= STALE_HEARTBEAT_SECONDS,
      );

      return {
        // The clock the numbers were read against: a dashboard that does not say when it was taken is
        // indistinguishable from a stale screenshot.
        as_of: new Date().toISOString(),
        jobs: {
          queued: tally(byStatus, 'queued'),
          running: tally(byStatus, 'running'),
          paused: tally(byStatus, 'paused'),
          succeeded: tally(byStatus, 'succeeded'),
          failed: tally(byStatus, 'failed'),
          cancelled: tally(byStatus, 'cancelled'),
          dead_letter: tally(byStatus, 'dead_letter'),
        },
        queue: {
          oldest_queued_seconds: Math.round(number(summary.oldest_queued_seconds) * 1000) / 1000,
          queued_stuck: number(summary.queued_stuck),
          healthy: number(summary.queued_stuck) === 0,
        },
        failures: {
          failed_last_24h: number(summary.failed_last_24h),
          dead_lettered: number(summary.dead_lettered),
          dead_letters_open: number(summary.dead_letters_open),
        },
        throughput: {
          succeeded_last_24h: number(summary.succeeded_last_24h),
          mean_job_seconds: Math.round(number(summary.mean_job_seconds) * 1000) / 1000,
          worst_job_seconds: Math.round(number(summary.worst_job_seconds) * 1000) / 1000,
        },
        workers: {
          registered: workers.length,
          live: live.length,
          stale: workers.length - live.length,
          by_pool: workers.reduce((acc, worker) => {
            acc[worker.pool] = (acc[worker.pool] ?? 0) + 1;
            return acc;
          }, {}),
          detail: workers.map((worker) => ({
            worker_id: worker.worker_id,
            pool: worker.pool,
            status: worker.status,
            concurrency: number(worker.concurrency),
            heartbeat_age_seconds: Math.round(number(worker.heartbeat_age_seconds) * 1000) / 1000,
            live: worker.status !== 'dead' && number(worker.heartbeat_age_seconds) <= STALE_HEARTBEAT_SECONDS,
            jobs_completed: number(worker.jobs_completed),
            jobs_failed: number(worker.jobs_failed),
            cpu_seconds: number(worker.cpu_seconds),
            last_error: worker.last_error,
          })),
        },
        spend: {
          last_24h_usd: Math.round(number(summary.spend_last_24h_usd) * 10000) / 10000,
          total_usd: Math.round(number(summary.spend_total_usd) * 10000) / 10000,
        },
        storage: {
          bytes: number(summary.storage_bytes),
          objects: number(summary.storage_objects),
          media_bytes: number(summary.storage_media_bytes),
          artefacts_bytes: number(summary.storage_artefacts_bytes),
        },
        providers: providerStatus ? await providerStatus() : { configured: false },
      };
    },

    /** Per-kind, per-provider usage over the last 24 hours: the cost monitor's raw material. */
    async usageWindow() {
      return run(PROVIDER_EVENTS);
    },
  };
}
